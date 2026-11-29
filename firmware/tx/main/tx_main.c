/*
 * AirTrace transmitter.
 *
 * Broadcasts a small ESP-NOW payload at a fixed OFDM/HT rate on a fixed channel.
 * The default ESP-NOW rate (1 Mbps 802.11b) carries no usable CSI, so the peer
 * rate is set explicitly with esp_now_set_peer_rate_config(); the deprecated
 * esp_wifi_config_espnow_rate() is not used. The exact prototype and the
 * WIFI_PHY_RATE_* constant were checked against the installed ESP-IDF headers
 * (see docs/SETUP.md and docs/CONTRACTS.md).
 *
 * Payload (12 bytes, little endian):
 *   magic "ATX1" | seq u32 | tx_time_us u32 | tx_power u8 | reserved u8
 *
 * This board needs power only: it is never connected to the Pi.
 */

#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#define AIRTRACE_TX_MAGIC 0x31585441u /* "ATX1" little endian */
#define REPORT_PERIOD_US (10 * 1000 * 1000)

static const char *TAG = "airtrace_tx";
static const uint8_t BROADCAST_MAC[ESP_NOW_ETH_ALEN] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint32_t seq;
    uint32_t tx_time_us;
    uint8_t tx_power_qdbm;
    uint8_t reserved;
} airtrace_tx_payload_t;

static esp_timer_handle_t s_send_timer;
static esp_timer_handle_t s_report_timer;
static volatile uint32_t s_seq;
static volatile uint32_t s_sent_window;
static volatile uint32_t s_send_errors;

static void send_cb(const wifi_tx_info_t *info, esp_now_send_status_t status)
{
    (void)info;
    if (status != ESP_NOW_SEND_SUCCESS) {
        s_send_errors++;
    }
}

static void send_tick(void *arg)
{
    (void)arg;
    airtrace_tx_payload_t payload = {
        .magic = AIRTRACE_TX_MAGIC,
        .seq = s_seq,
        .tx_time_us = (uint32_t)esp_timer_get_time(),
        .tx_power_qdbm = (uint8_t)CONFIG_ATRACE_TX_POWER_QDBM,
        .reserved = 0,
    };
    s_seq++;
    esp_err_t err = esp_now_send(BROADCAST_MAC, (const uint8_t *)&payload, sizeof(payload));
    if (err == ESP_OK) {
        s_sent_window++;
    } else {
        s_send_errors++;
    }
}

static void report_tick(void *arg)
{
    (void)arg;
    uint32_t sent = s_sent_window;
    s_sent_window = 0;
    /* This is the only place the TX board prints, and it is on its own UART:
     * the TX board is never connected to the Pi. */
    ESP_LOGI(TAG, "achieved %.1f pps (target %d), seq=%lu, send_errors=%lu",
             (double)sent / (REPORT_PERIOD_US / 1000000.0), CONFIG_ATRACE_TX_RATE_HZ,
             (unsigned long)s_seq, (unsigned long)s_send_errors);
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
    ESP_ERROR_CHECK(esp_wifi_start());

    /* Fixed channel and HT20, matching the receiver and the CSI contract. */
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CONFIG_ATRACE_CHANNEL, WIFI_SECOND_CHAN_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(CONFIG_ATRACE_TX_POWER_QDBM));
}

static void espnow_start(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_send_cb(send_cb));

    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, BROADCAST_MAC, ESP_NOW_ETH_ALEN);
    peer.channel = CONFIG_ATRACE_CHANNEL;
    peer.ifidx = WIFI_IF_STA;
    peer.encrypt = false;
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));

    esp_now_rate_config_t rate_config = {
        .phymode = WIFI_PHY_MODE_HT20,
        .rate = WIFI_PHY_RATE_MCS0_LGI,
        .ersu = false,
        .dcm = false,
    };
    esp_err_t err = esp_now_set_peer_rate_config(BROADCAST_MAC, &rate_config);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_now_set_peer_rate_config failed: %s", esp_err_to_name(err));
    }
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }

    wifi_start();
    espnow_start();

    uint8_t mac[6] = {0};
    ESP_ERROR_CHECK(esp_read_mac(mac, ESP_MAC_WIFI_STA));
    ESP_LOGI(TAG, "AirTrace TX on channel %d at %d Hz, MAC %02x:%02x:%02x:%02x:%02x:%02x",
             CONFIG_ATRACE_CHANNEL, CONFIG_ATRACE_TX_RATE_HZ, mac[0], mac[1], mac[2], mac[3],
             mac[4], mac[5]);

    const int64_t period_us = 1000000 / CONFIG_ATRACE_TX_RATE_HZ;
    const esp_timer_create_args_t send_args = {
        .callback = send_tick,
        .name = "airtrace_send",
    };
    ESP_ERROR_CHECK(esp_timer_create(&send_args, &s_send_timer));
    ESP_ERROR_CHECK(esp_timer_start_periodic(s_send_timer, period_us));

    const esp_timer_create_args_t report_args = {
        .callback = report_tick,
        .name = "airtrace_report",
    };
    ESP_ERROR_CHECK(esp_timer_create(&report_args, &s_report_timer));
    ESP_ERROR_CHECK(esp_timer_start_periodic(s_report_timer, REPORT_PERIOD_US));
}
