import secrets
import struct
import time

if __package__:
    from . import mbot_usb as usb
else:
    import mbot_usb as usb


BLOCK = 80
MAX_PROGRAM = 64 * 1024
STAGING = b"/flash/_xx_main.py"
MODE = b"\x0d\x00\x00"
FILE_STATUS = b"\x01\x00\x5e\xf0\x01\x00"


def check(source):
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Write a Python program before continuing.")
    data = source.encode("utf-8")
    if len(data) > MAX_PROGRAM:
        raise ValueError("Program exceeds the 64 KiB editor limit.")
    compile(source, "main.py", "exec", dont_inherit=True)
    return data


def settings(fd):
    index = secrets.randbelow(65520) + 1
    if usb.read_value(fd, index, "shield", 2) != "mbot2":
        raise OSError("CyberPi does not report an mBot2 shield.")

    def config(key):
        nonlocal index
        index += 1
        expr = f"__import__('config').read_config('{key}')"
        return usb.query(fd, index, expr, "Slot read", 2)

    return config


def selected(config):
    if config("run_script_type") != 2:
        return None
    slot = config("run_script_idx")
    if type(slot) is not int or not 1 <= slot <= 8:
        raise OSError("Unable to read program slot number from CyberPi.")
    return slot


def program_name(config, slot):
    name = config(f"user_script{slot}")
    if not isinstance(name, str) or not name.strip():
        raise usb.ReadingUnavailable("Unable to read program name from CyberPi.")
    return name.removeprefix("_xx_")


def target(fd, port):
    config = settings(fd)
    slot = selected(config)
    if slot is None:
        raise OSError("Select a user program slot in the CyberPi menu.")
    name = program_name(config, slot)
    filename = config("run_file_name")
    if not isinstance(filename, str) or not filename:
        raise OSError("Unable to read startup filename from CyberPi.")
    return dict(port=port, slot=slot, name=name, filename=filename)


def read_slots(fd):
    config = settings(fd)
    active = selected(config)
    filename = config("run_file_name")
    names = []
    for slot in range(1, 9):
        try:
            names.append(program_name(config, slot))
        except (usb.ReadingUnavailable, TimeoutError):
            names.append(None)
    if not any(names):
        raise OSError("No slot names received. Keeping the previous snapshot.")
    return dict(active=active, filename=filename, names=names, time=round(time.time() * 1000))


def file_packets(data):
    data += b"\n" * ((4 - len(data)) % BLOCK)
    checksum = 0
    for (word,) in struct.iter_unpack("<I", data):
        checksum ^= word

    def packet(command, payload):
        return usb.frame(struct.pack("<BBBBH", 1, 0, 0x5E, command, len(payload)) + payload)

    yield packet(1, struct.pack("<BII", 0, len(data), checksum) + STAGING)
    for offset in range(0, len(data), BLOCK):
        yield packet(2, struct.pack("<I", offset) + data[offset:offset + BLOCK])


def wait_for(buffer, prefix):
    while (body := usb.take_frame(buffer)) is not None:
        if body.startswith(prefix):
            return body[len(prefix):]
    return None


def prepare(fd):
    usb.exchange(fd, usb.frame(MODE), lambda b: wait_for(b, MODE), 3, "Transfer mode")
    for script in ("import config", 'config.write_config("repl_enable", False)'):
        result = usb.exchange(
            fd, usb.request(0, script, mode=4), lambda b: wait_for(b, b"\x28\x01\x00\x00"), 3, "Transfer setup"
        )
        if result not in (b'\x0c\x00{"ret":None}', b'\x0c\x00{"ret":null}'):
            raise OSError("CyberPi rejected transfer setup.")


def send(fd, data):
    prepare(fd)
    prepare(fd)
    for packet in file_packets(data):
        status = usb.exchange(fd, packet, lambda b: wait_for(b, FILE_STATUS), 3, "USB transfer")
        if status != b"\x00":
            raise OSError("CyberPi rejected the file. Check the program before trying again.")
    try:
        prepare(fd)
    except OSError as error:
        raise OSError("File received, but transfer completion was not confirmed. Check the CyberPi screen.") from error
