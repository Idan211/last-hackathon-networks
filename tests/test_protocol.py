"""Unit tests for binary packet serialization and fragmented TCP stream reading."""

import unittest
from common import config, protocol


class FragmentedMockSocket:
    """Simulates a TCP socket that returns at most chunk_size bytes per recv() call."""

    def __init__(self, data: bytes, chunk_size: int = 3):
        self._data = data
        self._offset = 0
        self._chunk_size = chunk_size

    def recv(self, max_bytes: int) -> bytes:
        if self._offset >= len(self._data):
            return b""
        step = min(max_bytes, self._chunk_size)
        chunk = self._data[self._offset : self._offset + step]
        self._offset += len(chunk)
        return chunk


class TestProtocol(unittest.TestCase):
    """Verify encoding, decoding, validation, and TCP fragmentation handling."""

    def test_offer_round_trip(self):
        raw = protocol.pack_offer(54321, config.DEFAULT_DEPOT_NAME)
        self.assertEqual(len(raw), 39)
        offer = protocol.unpack_offer(raw)
        self.assertEqual(offer.tcp_port, 54321)
        self.assertEqual(offer.depot_name, config.DEFAULT_DEPOT_NAME)

    def test_offer_rejects_bad_cookie_and_size(self):
        bad_cookie = b"\x00\x00\x00\x00" + protocol.pack_offer(8080, "Test")[4:]
        with self.assertRaises(protocol.ProtocolError):
            protocol.unpack_offer(bad_cookie)
        with self.assertRaises(protocol.ProtocolError):
            protocol.unpack_offer(b"\xab\xcd\xdc\xba\x02")

    def test_utf8_truncation_preserves_valid_characters(self):
        # Hebrew characters take 2 bytes each in UTF-8; 20 chars = 40 bytes -> must trim cleanly.
        long_hebrew = "א" * 20
        encoded = protocol.encode_fixed_string(long_hebrew, 32)
        self.assertEqual(len(encoded), 32)
        self.assertEqual(protocol.decode_fixed_string(encoded), "א" * 16)

    def test_petition_fragmented_tcp_stream(self):
        raw = protocol.pack_petition("Ada", "I repaired the main router in Sector 7.")
        # Simulate severe TCP fragmentation (2 bytes per recv).
        mock_sock = FragmentedMockSocket(raw, chunk_size=2)
        packet = protocol.recv_petition(mock_sock)
        self.assertEqual(packet.citizen_name, "Ada")
        self.assertEqual(packet.petition_text, "I repaired the main router in Sector 7.")

    def test_petition_rejects_empty_and_oversized(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.pack_petition("Ada", "")
        with self.assertRaises(protocol.ProtocolError):
            protocol.pack_petition("Ada", "A" * (config.MAX_PETITION_BYTES + 1))

    def test_verdict_fragmented_and_eof_error(self):
        raw = protocol.pack_verdict(
            config.RESULT_GRANTED,
            "Boris",
            "Ada actually fixed the network instead of demanding food.",
        )
        packet = protocol.recv_verdict(FragmentedMockSocket(raw, chunk_size=1))
        self.assertEqual(packet.result, config.RESULT_GRANTED)
        self.assertEqual(packet.rival_name, "Boris")
        self.assertIn("Ada actually fixed", packet.rationale)

        # Truncated stream must raise ConnectionClosedError.
        with self.assertRaises(protocol.ConnectionClosedError):
            protocol.recv_verdict(FragmentedMockSocket(raw[:-5], chunk_size=4))


if __name__ == "__main__":
    unittest.main()