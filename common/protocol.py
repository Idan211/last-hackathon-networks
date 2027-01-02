"""Binary packet encoding, decoding, and exact TCP stream helpers."""

from dataclasses import dataclass
import socket
import struct
from common import config

# Network byte order ('!', big-endian) struct definitions matching the specification
OFFER_STRUCT = struct.Struct("!IBH32s")            # 4 + 1 + 2 + 32 = 39 bytes
PETITION_HEADER_STRUCT = struct.Struct("!IB32sH")  # 4 + 1 + 32 + 2 = 39 bytes
VERDICT_HEADER_STRUCT = struct.Struct("!IBB32sH")  # 4 + 1 + 1 + 32 + 2 = 40 bytes


class ProtocolError(Exception):
    """Raised when a received packet violates the binary protocol specification."""


class ConnectionClosedError(ProtocolError):
    """Raised when a TCP peer closes the connection before a full packet is read."""


@dataclass(frozen=True)
class OfferPacket:
    """Represents a decoded UDP Offer announcement from a Depot."""

    tcp_port: int
    depot_name: str


@dataclass(frozen=True)
class PetitionPacket:
    """Represents a decoded TCP Petition sent from a Terminal to a Depot."""

    citizen_name: str
    petition_text: str


@dataclass(frozen=True)
class VerdictPacket:
    """Represents a decoded TCP Verdict sent from a Depot to a Terminal."""

    result: int
    rival_name: str
    rationale: str


def truncate_utf8(text: str, max_bytes: int) -> bytes:
    """Encode text as UTF-8 and safely truncate to at most max_bytes without splitting characters."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative.")
    encoded = text.encode(config.TEXT_ENCODING)
    if len(encoded) <= max_bytes:
        return encoded
    # Decoding with 'ignore' removes any incomplete trailing multi-byte UTF-8 sequence.
    return encoded[:max_bytes].decode(config.TEXT_ENCODING, errors="ignore").encode(
        config.TEXT_ENCODING
    )


def encode_fixed_string(text: str, length: int = config.NAME_FIELD_LEN) -> bytes:
    """Encode a string into a fixed-length UTF-8 byte field padded with 0x00 bytes."""
    truncated = truncate_utf8(text, length)
    return truncated.ljust(length, b"\x00")


def decode_fixed_string(raw: bytes) -> str:
    """Decode a null-padded UTF-8 byte field, tolerating corrupted byte sequences."""
    # Stop at the first null byte to ignore trailing padding or garbage bytes.
    clean_bytes = raw.split(b"\x00", 1)[0]
    return clean_bytes.decode(config.TEXT_ENCODING, errors="replace")


def recv_exact(sock: socket.socket, num_bytes: int) -> bytes:
    """Read exactly num_bytes from a TCP socket without busy-waiting."""
    if num_bytes < 0:
        raise ValueError("num_bytes must be non-negative.")
    if num_bytes == 0:
        return b""

    buffer = bytearray()
    while len(buffer) < num_bytes:
        chunk = sock.recv(num_bytes - len(buffer))
        if not chunk:
            raise ConnectionClosedError(
                f"Peer closed connection after {len(buffer)} of {num_bytes} expected bytes."
            )
        buffer.extend(chunk)
    return bytes(buffer)


# --- Offer Packet (UDP, Depot -> Terminal) ---

def pack_offer(tcp_port: int, depot_name: str) -> bytes:
    """Serialize an Offer packet into bytes."""
    if not (1 <= tcp_port <= 65535):
        raise ProtocolError(f"Invalid Depot TCP port: {tcp_port}")
    name_bytes = encode_fixed_string(depot_name, config.NAME_FIELD_LEN)
    return OFFER_STRUCT.pack(
        config.MAGIC_COOKIE,
        config.MSG_TYPE_OFFER,
        tcp_port,
        name_bytes,
    )


def unpack_offer(data: bytes) -> OfferPacket:
    """Validate and deserialize a raw UDP Offer packet."""
    if len(data) != OFFER_STRUCT.size:
        raise ProtocolError(
            f"Invalid Offer packet size: expected {OFFER_STRUCT.size}, got {len(data)}."
        )
    cookie, msg_type, tcp_port, raw_name = OFFER_STRUCT.unpack(data)
    if cookie != config.MAGIC_COOKIE:
        raise ProtocolError(f"Invalid magic cookie: {hex(cookie)}.")
    if msg_type != config.MSG_TYPE_OFFER:
        raise ProtocolError(f"Unexpected message type for Offer: {hex(msg_type)}.")
    if tcp_port == 0:
        raise ProtocolError("Offer packet contains invalid TCP port 0.")
    return OfferPacket(tcp_port=tcp_port, depot_name=decode_fixed_string(raw_name))


# --- Petition Packet (TCP, Terminal -> Depot) ---

def pack_petition(citizen_name: str, petition_text: str) -> bytes:
    """Serialize a Petition packet into bytes."""
    text_bytes = petition_text.encode(config.TEXT_ENCODING)
    if not (config.MIN_PETITION_BYTES <= len(text_bytes) <= config.MAX_PETITION_BYTES):
        raise ProtocolError(
            f"Petition length must be between {config.MIN_PETITION_BYTES} and "
            f"{config.MAX_PETITION_BYTES} bytes, got {len(text_bytes)}."
        )
    name_bytes = encode_fixed_string(citizen_name, config.NAME_FIELD_LEN)
    header = PETITION_HEADER_STRUCT.pack(
        config.MAGIC_COOKIE,
        config.MSG_TYPE_PETITION,
        name_bytes,
        len(text_bytes),
    )
    return header + text_bytes


def recv_petition(sock: socket.socket) -> PetitionPacket:
    """Read and validate a complete Petition packet from a TCP socket."""
    header_bytes = recv_exact(sock, PETITION_HEADER_STRUCT.size)
    cookie, msg_type, raw_name, petition_len = PETITION_HEADER_STRUCT.unpack(header_bytes)
    if cookie != config.MAGIC_COOKIE:
        raise ProtocolError(f"Invalid magic cookie in Petition: {hex(cookie)}.")
    if msg_type != config.MSG_TYPE_PETITION:
        raise ProtocolError(f"Unexpected message type for Petition: {hex(msg_type)}.")
    if not (config.MIN_PETITION_BYTES <= petition_len <= config.MAX_PETITION_BYTES):
        raise ProtocolError(f"Petition length out of bounds: {petition_len}.")

    text_bytes = recv_exact(sock, petition_len)
    petition_text = text_bytes.decode(config.TEXT_ENCODING, errors="replace")
    return PetitionPacket(
        citizen_name=decode_fixed_string(raw_name),
        petition_text=petition_text,
    )


# --- Verdict Packet (TCP, Depot -> Terminal) ---

def pack_verdict(result: int, rival_name: str, rationale: str) -> bytes:
    """Serialize a Verdict packet into bytes."""
    if result not in config.VALID_VERDICT_RESULTS:
        raise ProtocolError(f"Invalid verdict result code: {hex(result)}.")
    rationale_bytes = truncate_utf8(rationale, config.MAX_RATIONALE_BYTES)
    rival_bytes = encode_fixed_string(rival_name, config.NAME_FIELD_LEN)
    header = VERDICT_HEADER_STRUCT.pack(
        config.MAGIC_COOKIE,
        config.MSG_TYPE_VERDICT,
        result,
        rival_bytes,
        len(rationale_bytes),
    )
    return header + rationale_bytes


def recv_verdict(sock: socket.socket) -> VerdictPacket:
    """Read and validate a complete Verdict packet from a TCP socket."""
    header_bytes = recv_exact(sock, VERDICT_HEADER_STRUCT.size)
    cookie, msg_type, result, raw_rival, rationale_len = VERDICT_HEADER_STRUCT.unpack(
        header_bytes
    )
    if cookie != config.MAGIC_COOKIE:
        raise ProtocolError(f"Invalid magic cookie in Verdict: {hex(cookie)}.")
    if msg_type != config.MSG_TYPE_VERDICT:
        raise ProtocolError(f"Unexpected message type for Verdict: {hex(msg_type)}.")
    if result not in config.VALID_VERDICT_RESULTS:
        raise ProtocolError(f"Unknown verdict result code: {hex(result)}.")

    rationale_bytes = recv_exact(sock, rationale_len)
    rationale_text = rationale_bytes.decode(config.TEXT_ENCODING, errors="replace")
    return VerdictPacket(
        result=result,
        rival_name=decode_fixed_string(raw_rival),
        rationale=rationale_text,
    )