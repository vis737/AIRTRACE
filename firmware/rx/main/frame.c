#include "frame.h"

#include <string.h>

uint16_t airtrace_crc16(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xFFFF;
    for (size_t index = 0; index < length; index++) {
        crc ^= (uint16_t)data[index] << 8;
        for (int bit = 0; bit < 8; bit++) {
            if (crc & 0x8000) {
                crc = (uint16_t)((crc << 1) ^ 0x1021);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

size_t airtrace_build_frame(uint8_t type, const uint8_t *payload, uint16_t payload_len,
                            uint8_t *out, size_t out_len)
{
    const size_t header_size = 6;
    const size_t total = header_size + payload_len + 2;
    if (payload_len > AIRTRACE_MAX_PAYLOAD || out_len < total) {
        return 0;
    }

    out[0] = AIRTRACE_MAGIC_0;
    out[1] = AIRTRACE_MAGIC_1;
    out[2] = AIRTRACE_FRAME_VERSION;
    out[3] = type;
    out[4] = (uint8_t)(payload_len & 0xFF);        /* little endian */
    out[5] = (uint8_t)((payload_len >> 8) & 0xFF);
    if (payload_len > 0 && payload != NULL) {
        memcpy(&out[header_size], payload, payload_len);
    }

    const uint16_t crc = airtrace_crc16(out, header_size + payload_len);
    out[header_size + payload_len] = (uint8_t)(crc & 0xFF);
    out[header_size + payload_len + 1] = (uint8_t)((crc >> 8) & 0xFF);
    return total;
}
