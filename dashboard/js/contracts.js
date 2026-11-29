// GENERATED FILE - do not edit.
// Source of truth: backend/contracts.py + config.yaml.
// Regenerate with: python tasks.py contracts

export const SCHEMA_VERSION = 1;
export const FEATURE_VERSION = 1;
export const FRAME_VERSION = 1;
export const FRAME_MAGIC = [0xa5, 0x5a];
export const CSI_SUBCARRIERS = 64;
export const CSI_BYTES = 128;
export const NULL_SUBCARRIER_INDICES = [0, 1, 2, 3, 4, 5, 32, 59, 60, 61, 62, 63];
export const USED_SUBCARRIER_INDICES = [6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58];
export const WS_TOP_LEVEL_KEYS = ["schema_version", "ts", "mode", "source", "link", "presence", "activity", "position", "heatmap", "waterfall", "aps", "alerts", "health"];
export const MODES = ["A", "B", "C"];
export const SOURCES = ["live", "simulated", "replay"];
export const CHANNEL = 6;
export const TX_RATE_HZ = 100;
export const WS_HZ = 2.0;
export const ROOM = {
  width: 6.0,
  depth: 5.0,
  height: 2.7,
  gridCell: 1.0,
};
export const TX = {
  x: 0.5, y: 0.5, z: 1.2,
};
export const RX = {
  x: 3.0, y: 2.5, z: 1.0,
};
export const POSITION_DISCLAIMER = "Position estimated by fingerprinting. ESP32 cannot sense direction.";
export const SECURITY_DISCLAIMER = "Flags potentially suspicious APs; not proof of attack.";

// Room (x, y, z) -> three.js Y-up. Mirrors contracts.room_to_three().
export function toThree(x, y, z) {
  return [x - ROOM.width / 2, z, y - ROOM.depth / 2];
}
