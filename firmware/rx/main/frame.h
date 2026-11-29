/* AirTrace UART framing, mirroring backend/contracts.py exactly. */
#pragma once

#include <stddef.h>
#include <stdint.h>

#define AIRTRACE_MAGIC_0 0xA5
#define AIRTRACE_MAGIC_1 0x5A
#define AIRTRACE_FRAME_VERSION 1

#define AIRTRACE_TYPE_CSI 0x01
#define AIRTRACE_TYPE_STATS 0x02
#define AIRTRACE_TYPE_HELLO 0x03

#define AIRTRACE_MAX_PAYLOAD 1024
#define AIRTRACE_CSI_SUBCARRIERS 64
#define AIRTRACE_CSI_BYTES (AIRTRACE_CSI_SUBCARRIERS * 2)

/* CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no final xor. */
uint16_t airtrace_crc16(const uint8_t *data, size_t length);

/* Build one framed record. Returns the total length, or 0 if out_len is too small. */
size_t airtrace_build_frame(uint8_t type, const uint8_t *payload, uint16_t payload_len,
                            uint8_t *out, size_t out_len);
