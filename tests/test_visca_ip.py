from ptz_controller.protocols.visca_ip import (
    PAYLOAD_COMMAND,
    PAYLOAD_CONTROL,
    PAYLOAD_INQUIRY,
    ViscaIP,
    encode_packet,
)


class _Socket:
    def __init__(self):
        self.sent = []
        self.closed = False

    def sendto(self, data, address):
        self.sent.append((bytes(data), address))

    def close(self):
        self.closed = True


def test_command_packet_layout():
    payload = bytes.fromhex("8101040700ff")
    packet = encode_packet(payload, sequence=1, payload_type=PAYLOAD_COMMAND)
    assert packet[:8] == bytes.fromhex("0100000600000001")
    assert packet[8:] == payload


def test_inquiry_and_reset_headers():
    inquiry = encode_packet(bytes.fromhex("81090612ff"), sequence=4, payload_type=PAYLOAD_INQUIRY)
    assert inquiry[:4] == bytes.fromhex("01100005")
    assert inquiry[4:8] == bytes.fromhex("00000004")
    reset = encode_packet(b"\x01", sequence=0, payload_type=PAYLOAD_CONTROL)
    assert reset == bytes.fromhex("020000010000000001")


def _unique(sent):
    packets = []
    for packet, _address in sent:
        if not packets or packets[-1] != packet:
            packets.append(packet)
    return packets


def test_sequence_starts_at_one_after_reset_and_address_is_fixed():
    sock = _Socket()
    camera = ViscaIP("192.0.2.40", 52381, socket_factory=lambda: sock)
    camera.start()
    camera.preset_recall(1)
    camera.preset_recall(2)
    packets = _unique(sock.sent)
    assert packets[0] == bytes.fromhex("020000010000000001")
    assert sock.sent[0][1] == ("192.0.2.40", 52381)
    # 81 01 04 3F 02 01 FF is 7 bytes.
    assert packets[1][:8] == bytes.fromhex("0100000700000001")
    assert packets[1][8:] == bytes.fromhex("8101043f0201ff")
    assert packets[2][4:8] == bytes.fromhex("00000002")
    assert packets[2][8] == 0x81
    assert len(sock.sent) == 9


def test_payload_longer_than_16_is_rejected():
    try:
        encode_packet(b"\x81" + b"\x00" * 16, sequence=1)
    except ValueError as exc:
        assert "16" in str(exc)
    else:
        raise AssertionError("expected ValueError")
