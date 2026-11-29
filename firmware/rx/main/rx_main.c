/*
 * AirTrace receiver.
 *
 * Captures CSI from the transmitter's ESP-NOW frames and streams framed records
 * over UART0. Design rules enforced here:
 *
 *  - The CSI callback only copies into a queue item. No formatting, no UART I/O,
 *    no logging: it runs in the Wi-Fi task and must return immediately.
 *  - Frames with the wrong length or the wrong sender MAC are rejected and counted
 *    (exposed in STATS), never silently accepted.
 *  - The TX seq is carried through so the backend can compute loss. The two boards
 *    have independent clocks, so tx_time_us is recorded but never used for latency.
 *  - UART0 is the console on a DevKit V1, so binary mode silences logging at
 *    runtime; the bootloader banner is handled by the reader's resync logic.
 *
 * CSI geometry: ESP32 L-LTF, 64 subcarriers, int8, imaginary then real.
 * Verified against esp-csi csi_recv (wifi_csi_config_t field names, promiscuous
 * mode before CSI enable, WIFI_PS_NONE) and csi_data_read_parse.py (byte order).
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/uart.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "frame.h"

#define FW_MAJOR 0
#define FW_MINOR 4
#define FW_PATCH 0

#define QUEUE_DEPTH 32
#define REJECT_BINS 8
#define STATS_PERIOD_MS 1000
#define HELLO_PERIOD_MS 5000
#define TX_MAGIC "ATX1"
#define TX_PAYLOAD_BYTES 12

static const char *TAG = "airtrace_rx";

typedef struct {
    uint32_t seq;
    uint32_t tx_time_us;
    int8_t rssi;
    int8_t noise_floor;
    uint8_t channel;
    uint16_t len;
    int8_t data[AIRTRACE_CSI_BYTES];
} csi_item_t;

static QueueHandle_t s_queue;
static uint8_t s_tx_mac[6];
static bool s_filter_mac;
static volatile uint32_t s_dropped;      /* queue full */
static volatile uint32_t s_rejected;     /* bad length or wrong sender */
static volatile uint32_t s_unparsed;     /* TX magic not found, local sequence used */
static volatile uint32_t s_forwarded;
static volatile uint32_t s_rate_window;

/* Rejected-frame diagnostics. When the CSI length is not 128 every frame is
 * dropped, and without these fields the stream is simply empty. */
typedef struct {
    uint16_t len;
    uint16_t count;
} reject_bin_t;

static reject_bin_t s_reject_bins[REJECT_BINS];
static volatile uint16_t s_reject_other;   /* rejects whose len is not in a bin */
static volatile uint16_t s_reject_len_last; /* len of the most recent reject */
static uint8_t s_reject_mac_last[6];

static void record_reject(uint16_t len, const uint8_t *mac)
{
    s_reject_len_last = len;
    memcpy(s_reject_mac_last, mac, 6);
    for (int index = 0; index < REJECT_BINS; index++) {
        if (s_reject_bins[index].count > 0 && s_reject_bins[index].len == len) {
            if (s_reject_bins[index].count < 0xFFFF) {
                s_reject_bins[index].count++;
            }
            return;
        }
    }
    for (int index = 0; index < REJECT_BINS; index++) {
        if (s_reject_bins[index].count == 0) {
            s_reject_bins[index].len = len;
            s_reject_bins[index].count = 1;
            return;
        }
    }
    s_reject_other++;
}

static void write_le16(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)(value & 0xFF);
    p[1] = (uint8_t)((value >> 8) & 0xFF);
}

static void write_le32(uint8_t *p, uint32_t value)
{
    p[0] = (uint8_t)(value & 0xFF);
    p[1] = (uint8_t)((value >> 8) & 0xFF);
    p[2] = (uint8_t)((value >> 16) & 0xFF);
    p[3] = (uint8_t)((value >> 24) & 0xFF);
}

static void uart_send(const uint8_t *data, size_t length)
{
    uart_write_bytes(UART_NUM_0, (const char *)data, length);
}

/* Find the TX payload without depending on 802.11 header offsets. */
static bool parse_tx_payload(const wifi_csi_info_t *info, uint32_t *seq, uint32_t *tx_time_us)
{
    if (info->payload == NULL || info->payload_len < TX_PAYLOAD_BYTES) {
        return false;
    }
    const size_t scan = info->payload_len < 64 ? info->payload_len : 64;
    for (size_t offset = 0; offset + TX_PAYLOAD_BYTES <= scan; offset++) {
        if (memcmp(info->payload + offset, TX_MAGIC, 4) != 0) {
            continue;
        }
        *seq = (uint32_t)info->payload[offset + 4] | ((uint32_t)info->payload[offset + 5] << 8) |
               ((uint32_t)info->payload[offset + 6] << 16) |
               ((uint32_t)info->payload[offset + 7] << 24);
        *tx_time_us = (uint32_t)info->payload[offset + 8] |
                      ((uint32_t)info->payload[offset + 9] << 8) |
                      ((uint32_t)info->payload[offset + 10] << 16) |
                      ((uint32_t)info->payload[offset + 11] << 24);
        return true;
    }
    return false;
}

static void csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    (void)ctx;
    if (info == NULL || info->buf == NULL) {
        return;
    }
    if (s_filter_mac && memcmp(info->mac, s_tx_mac, 6) != 0) {
        s_rejected++;
        record_reject(info->len, info->mac);
        return;
    }
    if (info->len != AIRTRACE_CSI_BYTES) {
        s_rejected++;
        record_reject(info->len, info->mac);
        return;
    }

    static uint32_t s_local_seq;
    csi_item_t item;
    uint32_t seq = 0;
    uint32_t tx_time = 0;
    if (!parse_tx_payload(info, &seq, &tx_time)) {
        s_unparsed++;
        seq = s_local_seq;
    }
    s_local_seq++;

    item.seq = seq;
    item.tx_time_us = tx_time;
    item.rssi = (int8_t)info->rx_ctrl.rssi;
    item.noise_floor = (int8_t)info->rx_ctrl.noise_floor;
    item.channel = (uint8_t)info->rx_ctrl.channel;
    item.len = info->len;
    memcpy(item.data, info->buf, AIRTRACE_CSI_BYTES);

    if (xQueueSend(s_queue, &item, 0) != pdTRUE) {
        s_dropped++;
        return;
    }
    s_rate_window++;
    s_forwarded++;
}

static size_t send_csi(const csi_item_t *item)
{
    uint8_t payload[13 + AIRTRACE_CSI_BYTES];
    write_le32(&payload[0], item->seq);
    write_le32(&payload[4], item->tx_time_us);
    payload[8] = (uint8_t)item->rssi;
    payload[9] = (uint8_t)item->noise_floor;
    payload[10] = item->channel;
    payload[11] = (uint8_t)(item->len & 0xFF);
    payload[12] = (uint8_t)((item->len >> 8) & 0xFF);
    memcpy(&payload[13], item->data, item->len);

#if CONFIG_ATRACE_FRAME_MODE_TEXT
    static const char hex[] = "0123456789abcdef";
    char line[13 + 2 * AIRTRACE_CSI_BYTES + 64];
    int written = snprintf(line, sizeof(line), "ATCSI %lu %lu %d %d %u %u ",
                           (unsigned long)item->seq, (unsigned long)item->tx_time_us,
                           item->rssi, item->noise_floor, item->channel, item->len);
    for (int index = 0; index < item->len; index++) {
        const uint8_t byte = (uint8_t)item->data[index];
        line[written++] = hex[byte >> 4];
        line[written++] = hex[byte & 0x0F];
    }
    line[written++] = '\n';
    uart_send((const uint8_t *)line, (size_t)written);
    return (size_t)written;
#else
    uint8_t frame[16 + AIRTRACE_CSI_BYTES];
    size_t length = airtrace_build_frame(AIRTRACE_TYPE_CSI, payload, sizeof(payload), frame,
                                         sizeof(frame));
    if (length > 0) {
        uart_send(frame, length);
    }
    return length;
#endif
}

#if CONFIG_ATRACE_FRAME_MODE_TEXT
static int format_reject_hist(char *out, size_t out_len)
{
    int written = 0;
    for (int index = 0; index < REJECT_BINS; index++) {
        if (s_reject_bins[index].count == 0) {
            continue;
        }
        const int part = snprintf(&out[written], out_len - (size_t)written, "%s%u:%u",
                                  written > 0 ? "," : "", (unsigned int)s_reject_bins[index].len,
                                  (unsigned int)s_reject_bins[index].count);
        if (part < 0 || (size_t)part >= out_len - (size_t)written) {
            break;
        }
        written += part;
    }
    if (written == 0) {
        snprintf(out, out_len, "-");
        written = 1;
    }
    return written;
}
#endif /* CONFIG_ATRACE_FRAME_MODE_TEXT */

static void send_stats(uint32_t uptime_ms)
{
#if CONFIG_ATRACE_FRAME_MODE_TEXT
    char hist[96];
    format_reject_hist(hist, sizeof(hist));
    char line[256];
    int written = snprintf(line, sizeof(line),
                           "ATSTATS %lu %lu %lu %lu %lu %u %u 1 %u "
                           "%02x%02x%02x%02x%02x%02x %s %u\n",
                           (unsigned long)s_dropped, (unsigned long)s_rejected,
                           (unsigned long)s_unparsed, (unsigned long)uptime_ms,
                           (unsigned long)s_forwarded, (unsigned int)s_rate_window,
                           CONFIG_ATRACE_CHANNEL, (unsigned int)s_reject_len_last,
                           s_reject_mac_last[0], s_reject_mac_last[1], s_reject_mac_last[2],
                           s_reject_mac_last[3], s_reject_mac_last[4], s_reject_mac_last[5], hist,
                           (unsigned int)s_reject_other);
    uart_send((const uint8_t *)line, (size_t)written);
#else
    uint8_t payload[66];
    write_le32(&payload[0], s_dropped);
    write_le32(&payload[4], s_rejected);
    write_le32(&payload[8], s_unparsed);
    write_le32(&payload[12], uptime_ms);
    write_le32(&payload[16], s_forwarded);
    write_le16(&payload[20], (uint16_t)s_rate_window);
    payload[22] = CONFIG_ATRACE_CHANNEL;
    payload[23] = 0; /* frame mode: binary */
    write_le16(&payload[24], s_reject_len_last);
    memcpy(&payload[26], s_reject_mac_last, 6);
    for (int index = 0; index < REJECT_BINS; index++) {
        write_le16(&payload[32 + 4 * index], s_reject_bins[index].len);
        write_le16(&payload[34 + 4 * index], s_reject_bins[index].count);
    }
    write_le16(&payload[64], s_reject_other);
    uint8_t frame[96];
    size_t length = airtrace_build_frame(AIRTRACE_TYPE_STATS, payload, sizeof(payload), frame,
                                         sizeof(frame));
    if (length > 0) {
        uart_send(frame, length);
    }
#endif
    s_rate_window = 0;
}

static void send_hello(void)
{
    uint8_t mac[6] = {0};
    esp_read_mac(mac, ESP_MAC_WIFI_STA);

#if CONFIG_ATRACE_FRAME_MODE_TEXT
    char line[128];
    int written = snprintf(line, sizeof(line), "ATHELLO %d.%d.%d %d %02x%02x%02x%02x%02x%02x 1 0\n",
                           FW_MAJOR, FW_MINOR, FW_PATCH, CONFIG_ATRACE_CHANNEL, mac[0], mac[1],
                           mac[2], mac[3], mac[4], mac[5]);
    uart_send((const uint8_t *)line, (size_t)written);
#else
    uint8_t payload[12];
    payload[0] = FW_MAJOR;
    payload[1] = FW_MINOR;
    payload[2] = FW_PATCH;
    payload[3] = CONFIG_ATRACE_CHANNEL;
    memcpy(&payload[4], mac, 6);
    payload[10] = 0; /* binary */
    payload[11] = 0; /* target: esp32 */
    uint8_t frame[32];
    size_t length = airtrace_build_frame(AIRTRACE_TYPE_HELLO, payload, sizeof(payload), frame,
                                         sizeof(frame));
    if (length > 0) {
        uart_send(frame, length);
    }
#endif
    ESP_LOGI(TAG, "HELLO %d.%d.%d channel %d mac %02x:%02x:%02x:%02x:%02x:%02x", FW_MAJOR,
             FW_MINOR, FW_PATCH, CONFIG_ATRACE_CHANNEL, mac[0], mac[1], mac[2], mac[3], mac[4],
             mac[5]);
}

static void writer_task(void *arg)
{
    (void)arg;
    csi_item_t item;
    uint32_t last_stats_ms = 0;
    uint32_t last_hello_ms = 0;

    for (;;) {
        while (xQueueReceive(s_queue, &item, 0) == pdTRUE) {
            send_csi(&item);
        }
        const uint32_t now_ms = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
        if (last_hello_ms == 0 || now_ms - last_hello_ms >= HELLO_PERIOD_MS) {
            send_hello();
            last_hello_ms = now_ms;
        }
        if (last_stats_ms == 0 || now_ms - last_stats_ms >= STATS_PERIOD_MS) {
            send_stats(now_ms);
            last_stats_ms = now_ms;
        }
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}

static void parse_mac(const char *text, uint8_t mac[6], bool *is_set)
{
    unsigned int values[6] = {0};
    if (sscanf(text, "%02x:%02x:%02x:%02x:%02x:%02x", &values[0], &values[1], &values[2],
               &values[3], &values[4], &values[5]) == 6) {
        bool any = false;
        for (int index = 0; index < 6; index++) {
            mac[index] = (uint8_t)values[index];
            any = any || (mac[index] != 0);
        }
        *is_set = any;
        return;
    }
    memset(mac, 0, 6);
    *is_set = false;
}

static void wifi_start(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    wifi_init_config_t init_config = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init_config));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));

    wifi_config_t sta_config = {0};
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_config));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CONFIG_ATRACE_CHANNEL, WIFI_SECOND_CHAN_NONE));
}

static void espnow_start(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    esp_now_peer_info_t peer = {0};
    const uint8_t broadcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    memcpy(peer.peer_addr, broadcast, 6);
    peer.channel = CONFIG_ATRACE_CHANNEL;
    peer.ifidx = WIFI_IF_STA;
    peer.encrypt = false;
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));
}

static void csi_start(void)
{
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));

    wifi_csi_config_t csi_config = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = false,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_config));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_rx_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }

    s_queue = xQueueCreate(QUEUE_DEPTH, sizeof(csi_item_t));
    configASSERT(s_queue);

    parse_mac(CONFIG_ATRACE_TX_MAC, s_tx_mac, &s_filter_mac);

    wifi_start();
    espnow_start();
    csi_start();

    ESP_ERROR_CHECK(uart_set_baudrate(UART_NUM_0, CONFIG_ATRACE_UART_BAUD));

    ESP_LOGI(TAG, "AirTrace RX %d.%d.%d, channel %d, UART %d baud, MAC filter %s", FW_MAJOR,
             FW_MINOR, FW_PATCH, CONFIG_ATRACE_CHANNEL, CONFIG_ATRACE_UART_BAUD,
             s_filter_mac ? "on" : "off (accepting any sender)");

    xTaskCreate(writer_task, "airtrace_writer", 4096, NULL, 10, NULL);

#if CONFIG_ATRACE_FRAME_MODE_BINARY
    /* UART0 is the console on a DevKit V1: any log line would corrupt frames. */
    esp_log_level_set("*", ESP_LOG_NONE);
#endif
}
