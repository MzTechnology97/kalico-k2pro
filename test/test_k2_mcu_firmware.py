import hashlib
import importlib.util
import pathlib
import struct

import pytest

spec = importlib.util.spec_from_file_location(
    "k2_mcu_firmware",
    pathlib.Path(__file__).resolve().parent.parent
    / "scripts"
    / "k2_mcu_firmware.py",
)
k2fw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k2fw)

PATCH = 0x54F6


def fake_stock(poly):
    image = bytearray(0x7000)
    struct.pack_into("<II", image, 0, 0x20008000, 0x080033F9)
    image[PATCH : PATCH + 4] = k2fw.thumb_branch(
        0x08003000 + PATCH, 0x08006D30, link=True
    )
    return k2fw.seal(image, "noz0_021_000", poly)


def fake_kalico():
    image = bytearray(0x400)
    struct.pack_into("<II", image, 0, 0x20008000, 0x0800B101)
    return bytes(image)


def test_branch_encoding_matches_the_known_k2_images():
    # bytes found in Jacob10383's native-mcu-beta images and the stock nozzle file
    assert (
        k2fw.thumb_branch(0x080084F6, 0x080030DC, link=False).hex()
        == "faf7f1bd"
    )
    assert (
        k2fw.thumb_branch(0x080084FC, 0x080030DC, link=False).hex()
        == "faf7eebd"
    )
    assert (
        k2fw.thumb_branch(0x080084F6, 0x08006D30, link=True).hex() == "fef71bfc"
    )


@pytest.mark.parametrize("poly", [0x8005, 0x1021])
def test_pack_builds_a_valid_container(poly):
    stock = fake_stock(poly)
    bases = {hashlib.sha256(stock).hexdigest(): (PATCH, poly)}
    image, version = k2fw.pack(stock, fake_kalico(), bases)
    assert k2fw.header_ok(image, poly)
    assert image[0x200:0x20C].decode() == version
    assert (
        version.startswith("kal0_") and version[8] == "_" and len(version) == 12
    )
    assert image[0xDC:0x104] == k2fw.TRAMPOLINE
    assert image[PATCH : PATCH + 4] == k2fw.thumb_branch(
        0x08003000 + PATCH, 0x080030DC, link=False
    )
    assert image[0x8000:0x8400] == fake_kalico()


def test_pack_refuses_unknown_or_mislinked_input():
    stock = fake_stock(0x8005)
    with pytest.raises(ValueError, match="unknown stock"):
        k2fw.pack(stock, fake_kalico(), {})
    bases = {hashlib.sha256(stock).hexdigest(): (PATCH, 0x8005)}
    wrong = bytearray(fake_kalico())
    struct.pack_into("<I", wrong, 4, 0x08003101)  # linked at the stock address
    with pytest.raises(ValueError, match="not linked"):
        k2fw.pack(stock, bytes(wrong), bases)
    with pytest.raises(ValueError, match="no bl"):
        k2fw.pack(
            stock,
            fake_kalico(),
            {hashlib.sha256(stock).hexdigest(): (PATCH + 8, 0x8005)},
        )
