import os
import select
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

if sys.platform in ("linux", "darwin"):
    import termios

    from tools import mbot_usb


TOOL = Path(__file__).resolve().parents[1] / "tools" / "mbot_usb.py"
FIRMWARE_REQUEST = bytes.fromhex("f3 17 24 00 28 01 9b b1 1e 00") + b"cyberpi.get_firmware_version()\x61\xf4"
FIRMWARE_REPLY = bytes.fromhex("f3 0c 19 00 28 01 9b b1 13 00") + b'{"ret":"44.01.017"}\x4a\xf4'
INDEX = 0xB19B


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX USB serial ports")
class CyberPiProtocolTest(unittest.TestCase):
    def test_firmware_request_matches_capture(self):
        self.assertEqual(mbot_usb.request(INDEX, "cyberpi.get_firmware_version()"), FIRMWARE_REQUEST)

    def test_fragmented_reply(self):
        data = bytearray()
        for byte in FIRMWARE_REPLY[:-1]:
            data.append(byte)
            self.assertIsNone(mbot_usb.reply(data, INDEX))
        data.append(FIRMWARE_REPLY[-1])
        self.assertEqual(mbot_usb.reply(data, INDEX), {"ret": "44.01.017"})

    def test_truncated_frame_never_hides_the_next_reply(self):
        for length in range(len(FIRMWARE_REPLY)):
            with self.subTest(length=length):
                data = bytearray(FIRMWARE_REPLY[:length] + FIRMWARE_REPLY)
                self.assertEqual(mbot_usb.reply(data, INDEX), {"ret": "44.01.017"})

    def test_ignores_corruption_and_recovers_in_same_read(self):
        for position in (1, 5, 8, -2, -1):
            with self.subTest(position=position):
                bad = bytearray(FIRMWARE_REPLY)
                bad[position] ^= 1
                if position in (5, 8):
                    bad[-2] = sum(bad[4:-2]) % 256
                self.assertIsNone(mbot_usb.reply(bad.copy(), INDEX))
                data = bytearray(b"boot\r\n\xf3\xf4\x00\x01") + bad + FIRMWARE_REPLY
                self.assertEqual(mbot_usb.reply(data, INDEX), {"ret": "44.01.017"})

    def test_wrong_request_and_invalid_json_are_ignored(self):
        self.assertIsNone(mbot_usb.reply(bytearray(FIRMWARE_REPLY), 0xB09B))
        data = bytearray(mbot_usb.request(INDEX, '{"ret": 3 + 4}'))
        self.assertIsNone(mbot_usb.reply(data, INDEX))

    def test_no_implicit_choice_for_missing_or_ambiguous_adapters(self):
        for candidates in ([], ["/dev/ttyUSB0", "/dev/ttyUSB1"]):
            with mock.patch.object(mbot_usb, "ports", return_value=candidates):
                with self.assertRaises(OSError):
                    mbot_usb.detect_port()

    def test_macos_ioreg_parser_selects_only_cyberpi_ch340_adapters(self):
        sample = """\
+-o Root  <class IORegistryEntry>
  +-o USB31Bus  <class AppleT8112USBXHCI>
    +-o USB2.0-Serial@00100000  <class IOUSBHostDevice>
    | {
    |   "idVendor" = 6790
    |   "idProduct" = 29987
    | }
    | +-o IOUSBHostInterface@0  <class IOUSBHostInterface>
    |   +-o usbserial  <class AppleUSBCHCOM>
    |     +-o IOSerialBSDClient  <class IOSerialBSDClient>
    |       {
    |         "IOCalloutDevice" = "/dev/cu.wchusbserial110"
    |       }
    +-o OtherAdapter@00200000  <class IOUSBHostDevice>
      {
        "idVendor" = 1027
        "idProduct" = 24577
      }
      +-o IOSerialBSDClient  <class IOSerialBSDClient>
        {
          "IOCalloutDevice" = "/dev/cu.usbserial-OTHER"
        }
"""
        self.assertEqual(mbot_usb.parse_macos_ioreg(sample), ["/dev/cu.wchusbserial110"])


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX pseudo-terminals")
class UsbCommandTest(unittest.TestCase):
    def setUp(self):
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)

    def test_command_queries_firmware_and_restores_terminal(self):
        before = termios.tcgetattr(self.slave)
        command = [sys.executable, str(TOOL), "--port", os.ttyname(self.slave), "firmware"]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            self.assertTrue(select.select([self.master], [], [], 3)[0])
            frame = os.read(self.master, 1024)
            self.assertEqual(frame[10:-2], b"cyberpi.get_firmware_version()")
            response = bytearray(FIRMWARE_REPLY)
            response[6:8] = frame[6:8]
            response[-2] = sum(response[4:-2]) % 256
            self.assertEqual(termios.tcgetattr(self.slave)[4:6], [termios.B115200] * 2)
            os.write(self.master, b"boot\r\n" + response)
            stdout, stderr = process.communicate(timeout=3)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertIn(b"44.01.017", stdout)
        after = termios.tcgetattr(self.slave)
        pendin = getattr(termios, "PENDIN", 0)
        after[3] &= ~pendin
        before[3] &= ~pendin
        self.assertEqual(after, before)

    def test_silent_port_times_out(self):
        with mbot_usb.serial_port(os.ttyname(self.slave)) as fd:
            with self.assertRaises(TimeoutError):
                mbot_usb.read_value(fd, 1, "firmware", timeout=0.01)

    def test_late_arm_reply_does_not_replace_zero_claw_reading(self):
        arm = bytes.fromhex("f3 03 10 00 28 01 03 00 0a 00") + b'{"ret":15}\x5d\xf4'
        claw = bytes.fromhex("f3 02 0f 00 28 01 04 00 09 00") + b'{"ret":0}\x27\xf4'
        with mbot_usb.serial_port(os.ttyname(self.slave)) as fd:
            os.write(self.master, arm + claw)
            self.assertEqual(mbot_usb.read_value(fd, 4, "claw"), 0)
            self.assertTrue(select.select([self.master], [], [], 1)[0])
            self.assertEqual(os.read(self.master, 1024)[10:-2], b"cyberpi.mbot2.servo_get('S3')")

    def test_reports_device_error_instead_of_waiting_for_more_bytes(self):
        error = bytes.fromhex("f3 0c 19 00 28 01 9e b1 13 00") + b'{"err":"NameError"}\x19\xf4'
        with mbot_usb.serial_port(os.ttyname(self.slave)) as fd:
            os.write(self.master, error)
            with self.assertRaisesRegex(OSError, "NameError"):
                mbot_usb.read_value(fd, 0xB19E, "distance", timeout=0.1)

    def test_second_client_cannot_share_the_port(self):
        path = os.ttyname(self.slave)
        with mbot_usb.serial_port(path):
            with self.assertRaises(BlockingIOError):
                with mbot_usb.serial_port(path):
                    self.fail("Port already in use")
