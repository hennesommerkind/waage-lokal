"""WPP – das Withings-eigene Protokoll, so wie es die Body+ (WBS05) über Bluetooth LE spricht.

Rahmen:   0x01 | Befehl u16 BE | Länge u16 BE | TLV*
TLV:      Typ u16 BE | Länge u16 BE | Wert   (Zeichenketten/Bytefolgen mit 1 Längenbyte davor)

Die Protokollkenntnis stammt aus dem MIT-lizenzierten Projekt „openwithings“
(Nikita Bogdanov, https://github.com/totruok/openwithings), das auf einer Body+ mit
Firmware 1651 getestet ist, sowie aus den dort genannten Vorarbeiten.
"""
from __future__ import annotations

import hashlib
import struct
from datetime import datetime, timezone

# --- Bluetooth-Oberfläche -------------------------------------------------------------
WITH_MARK = "5749-5448"  # ASCII "WITH" in allen Withings-UUIDs
SERVICE_UUID = "00000020-5749-5448-0005-000000000000"
TXRX_UUID = "00000024-5749-5448-0005-000000000000"

# --- Befehle -------------------------------------------------------------------------
CMD_ERROR = 256
CMD_PROBE = 257
CMD_WIFI_GET_SETTINGS = 260
CMD_WIFI_SETTINGS = 265
CMD_SCALE_SESSION = 269
CMD_STORED_MEASURE = 271
CMD_DISCONNECT = 272
CMD_CONNECT_REASON = 273
CMD_SETUP_OK = 275
CMD_SYNC_OK = 277
CMD_PROBE_CHALLENGE = 296
CMD_FEATURE_MASK_GET = 305
CMD_ASSOCIATION_KEYS_SET = 308
CMD_TIME_SET = 1281
SLAVE_REQ = 0x4000  # Bit im Befehl: Anfrage geht von der Waage aus

# --- TLV-Typen -----------------------------------------------------------------------
T_NULL = 256
T_PROBE_REPLY = 257
T_WIFI_ENABLE = 270
T_CMDERROR = 272
T_SCALE_SESSION = 274
T_STORED_ACTION = 276
T_STORED_STATUS = 277
T_STORED_META = 278
T_STORED_DATA = 279
T_CONNECT_REASON = 280
T_PROBE_CHALLENGE = 290
T_PROBE_CHALLENGE_RESPONSE = 291
T_APP_PROBE = 298
T_STORED_META_EXTEND = 299
T_FACTORY_STATE = 300
T_FEATURE_MASK = 307
T_ACCOUNT_KEY = 309
T_ADV_KEY = 310
T_TIME_SET = 1281
T_APP_PROBE_OS_VERSION = 2344

STORED_GETSTATE, STORED_GETALL, STORED_DELALL = 0, 1, 2

CONNECT_REASONS = {0: "unbekannt", 1: "Knopf gedrückt", 2: "Wiegung", 3: "Firmware-Update"}

# Messarten wie in der öffentlichen Withings-Schnittstelle. Die Waage liefert Massen in kg.
MEAS_TYPES = {
    1: "weight",        # Gewicht
    5: "fat_free_mass",
    6: "fat_ratio",
    8: "fat_mass",      # Fettmasse
    11: "heart_rate",
    76: "muscle_mass",  # Muskelmasse
    77: "hydration",    # Wasser
    88: "bone_mass",    # Knochenmasse
}


# ------------------------------------------------------------------------- Kodieren
def wstr(s: str) -> bytes:
    b = s.encode()
    if len(b) > 255:
        raise ValueError("Zeichenkette zu lang")
    return bytes([len(b)]) + b


def wbytes(b: bytes) -> bytes:
    return bytes([len(b)]) + b


def tlv(t: int, payload: bytes = b"") -> bytes:
    return struct.pack(">HH", t, len(payload)) + payload


def frame(cmd: int, *tlvs: bytes) -> bytes:
    body = b"".join(tlvs)
    return b"\x01" + struct.pack(">HH", cmd, len(body)) + body


def challenge_answer(challenge: bytes, mac: str, secret: str) -> bytes:
    """SHA1(Challenge || MAC als Text || Schlüssel) – gilt in beide Richtungen."""
    return hashlib.sha1(challenge + mac.encode() + secret.encode()).digest()


# ------------------------------------------------------------------------- Dekodieren
class Reader:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def left(self) -> int:
        return len(self.b) - self.i

    def take(self, n: int) -> bytes:
        if self.i + n > len(self.b):
            raise ValueError("zu kurz")
        v = self.b[self.i:self.i + n]
        self.i += n
        return v

    def u8(self): return self.take(1)[0]
    def i8(self): return struct.unpack(">b", self.take(1))[0]
    def u16(self): return struct.unpack(">H", self.take(2))[0]
    def i16(self): return struct.unpack(">h", self.take(2))[0]
    def u32(self): return struct.unpack(">I", self.take(4))[0]
    def i32(self): return struct.unpack(">i", self.take(4))[0]
    def s(self): return self.take(self.u8()).decode(errors="replace")
    def by(self): return self.take(self.u8())


def frame_cmd(fr: bytes) -> tuple[int, bool]:
    """(Befehl ohne Richtungsbit, kommt von der Waage aus eigenem Antrieb)."""
    raw = struct.unpack(">H", fr[1:3])[0]
    return raw & 0x3FFF, bool(raw & SLAVE_REQ)


def parse_tlvs(payload: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i + 4 <= len(payload):
        t, ln = struct.unpack(">HH", payload[i:i + 4])
        out.append((t, payload[i + 4:i + 4 + ln]))
        i += 4 + ln
    return out


def tlvs_of(frames: list[bytes]) -> list[tuple[int, bytes]]:
    out: list[tuple[int, bytes]] = []
    for fr in frames:
        out += parse_tlvs(fr[5:])
    return out


def error_of(frames: list[bytes]) -> dict | None:
    """Fehlerantwort der Waage (CMD_ERROR) oder None."""
    for t, v in tlvs_of(frames):
        if t == T_CMDERROR:
            try:
                r = Reader(v)
                return {"cmd": r.u16(), "err": r.i32()}
            except ValueError:
                return {"cmd": 0, "err": 0, "raw": v.hex()}
    for fr in frames:
        if frame_cmd(fr)[0] == CMD_ERROR:
            return {"cmd": 0, "err": 0, "raw": fr.hex()}
    return None


def decode_probe_reply(v: bytes) -> dict:
    r = Reader(v)
    return dict(vid=r.u16(), pid=r.u16(), name=r.s(), mac=r.s(), secret=r.s(), hardVersion=r.u32(),
                mfgId=r.s(), blVersion=r.u32(), softVersion=r.u32(), rescueVersion=r.u32())


def decode_challenge(v: bytes) -> tuple[str, bytes]:
    r = Reader(v)
    return r.s(), r.by()


def decode_stored_status(v: bytes) -> dict:
    r = Reader(v)
    return dict(cnt=r.i16(), oldest=r.i32(), wifiConfigured=r.i8())


def decode_stored_meta(v: bytes) -> dict:
    r = Reader(v)
    uid = r.u32()
    cnt = r.u8()
    # Die Benutzerliste kommt mit eigenem Längenbyte (höchstens 3 Einträge)
    if r.left() >= 1 + 4 * cnt + 5 or cnt == 0:
        n = r.u8()
        ids = [r.u32() for _ in range(n)]
    else:
        ids = [r.u32() for _ in range(cnt)]
    return dict(uid=uid, userIdCnt=cnt, userId=ids, attrib=r.u8(), time=r.u32())


def decode_stored_data(v: bytes) -> dict:
    r = Reader(v)
    value, mtype, exp = r.i32(), r.u16(), r.i16()
    return dict(type=mtype, name=MEAS_TYPES.get(mtype, f"type{mtype}"), raw=value, exponent=exp,
                value=round(value * (10.0 ** exp), 6))


def measurements_of(frames: list[bytes]) -> list[dict]:
    """Antwort auf GETALL in einzelne Wiegungen zerlegen."""
    groups: list[dict] = []
    cur: dict | None = None
    for t, v in tlvs_of(frames):
        try:
            if t == T_STORED_META:
                cur = {"meta": decode_stored_meta(v), "algo": None, "data": []}
                groups.append(cur)
            elif t == T_STORED_META_EXTEND and cur is not None and v:
                cur["algo"] = v[0]
            elif t == T_STORED_DATA and cur is not None:
                cur["data"].append(decode_stored_data(v))
        except ValueError:
            continue
    return groups


def iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


class Reassembler:
    """Setzt Benachrichtigungen (an der MTU zerteilt) wieder zu ganzen Rahmen zusammen."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self.buf.extend(data)
        out: list[bytes] = []
        while len(self.buf) >= 5:
            if self.buf[0] != 0x01:
                self.buf.clear()  # aus dem Tritt: verwerfen, nächster Rahmen beginnt sauber
                break
            ln = struct.unpack(">H", self.buf[3:5])[0]
            if len(self.buf) < 5 + ln:
                break
            out.append(bytes(self.buf[:5 + ln]))
            del self.buf[:5 + ln]
        return out


# ------------------------------------------------------------------------- Benutzerliste
def scale_session_messages(body: dict) -> list[bytes]:
    """Antwort einer „Waagen-Sitzung“ so verpacken, wie die Health-Mate-App sie in die Waage schiebt."""
    import json
    data = '{"status":0,"body":' + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "}" + "\\0"
    chunks, cur = [], ""
    for ch in data:
        if len((cur + ch).encode()) > 64:
            chunks.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        chunks.append(cur)
    tlvs = [tlv(T_SCALE_SESSION, wstr(c)) for c in chunks] + [tlv(T_NULL)]
    msgs: list[list[bytes]] = []
    part: list[bytes] = []
    size = 5
    for t in tlvs:
        if part and size + len(t) > 200:
            msgs.append(part)
            part, size = [], 5
        part.append(t)
        size += len(t)
    msgs.append(part)
    return [frame(CMD_SCALE_SESSION, *m) for m in msgs]
