"""Manuals, register maps and netlists."""
from pathlib import Path

import pytest
from fpdf import FPDF

from probewise import docs, netlist, profile, svd

HERE = Path(__file__).parent


def make_pdf(path, pages):
    """pages: (outline title, level, text lines)"""
    pdf = FPDF()
    pdf.set_font("Helvetica", size=10)
    for title, level, lines in pages:
        pdf.add_page()
        if title:
            pdf.start_section(title, level=level)
        for x in lines:
            pdf.cell(0, 5, x, new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))


@pytest.fixture
def manual(tmp_path):
    reg = lambda n, extra: [f"6.3.3 clock configuration register ({n})", "Address offset: 0x08", "Reset value: 0x0000 0000", extra]
    make_pdf(tmp_path / "rm0090.pdf", [
        ("6 Clocks for STM32F42xxx and STM32F43xxx", 0, reg("RCC_CFGR", "variant forty-two")),
        ("7 Clocks for STM32F405xx/07xx and STM32F415xx/17xx", 0, reg("RCC_CFGR", "variant zero-seven")),
        ("17 Advanced timers (TIM1 and TIM8)", 0, reg("TIMx_CR1", "advanced")),
        ("18 General-purpose timers (TIM2 to TIM5)", 0, reg("TIMx_CR1", "general")),
        ("8 GPIO", 0, reg("GPIOx_MODER", "port mode")),
        ("10 DMA", 0, ["Table 42. DMA1 request mapping", "Channel 4 USART2_RX USART2_TX"]),
    ])
    db = docs.connect(tmp_path / "i.sqlite")
    docs.ingest(db, tmp_path / "rm0090.pdf")
    return db


def test_register_picks_the_chapter_for_this_chip(manual):
    pages = {c: docs.find_register(manual, "RCC_CFGR", c)[0]["page"] for c in ("STM32F407VG", "STM32F429ZI", "STM32F417IG")}
    assert pages == {"STM32F407VG": 2, "STM32F429ZI": 1, "STM32F417IG": 2}
    assert docs.find_register(manual, "RCC_CFGR", "STM32F407VG")[1]["applies_to_chip"] is False


def test_register_picks_the_chapter_for_this_instance(manual):
    assert [docs.find_register(manual, q)[0]["page"] for q in ("TIM1_CR1", "TIM3_CR1", "TIM8.CR1")] == [3, 4, 3]
    assert docs.find_register(manual, "GPIOB_MODER")[0]["page"] == 5


def test_search_prefers_exact_names(manual):
    assert docs.search(manual, "which stream for USART2_TX")[0]["page"] == 6
    with pytest.raises(ValueError):
        docs.search(manual, "what is the")
    assert docs.search(manual, 'odd "quotes" AND (brackets*') is not None


def test_part_shorthand():
    s = "for STM32F405xx/07xx and STM32F415xx/17xx"
    assert [docs.applies_to(s, c) for c in ("STM32F407VG", "STM32F417", "STM32F429", None)] == [True, True, False, None]
    assert docs.applies_to("Power controller", "STM32F407") is None


def test_locate_and_render(manual, tmp_path):
    hit = docs.locate(manual, "rm0090", "USART2_TX")[0]
    assert hit["page"] == 6 and 0 < hit["x"] < 1 and 0 < hit["y"] < 0.2
    assert docs.render(manual, "rm0090", 6, (0, 0, 0.5, 0.5)).startswith(b"\x89PNG")
    assert "USART2_RX" in docs.read_layout(manual, "rm0090", 6)


def test_reindexing_replaces(manual, tmp_path):
    make_pdf(tmp_path / "rm0090.pdf", [("1 New", 0, ["fresh text"])])
    docs.ingest(manual, tmp_path / "rm0090.pdf")
    assert [d["pages"] for d in docs.listing(manual)] == [1]
    assert not docs.find_register(manual, "RCC_CFGR")


def test_svd():
    s = svd.load(HERE / "mini.svd")
    assert s.find("USART6.CR1.UE")[1].address == 0x4001140C  # derived from USART1
    assert s.find("RCC_PLLCFGR")[1].fields[0].get(0b101 << 6) == 5  # PLLN0..2 read as one number
    assert len(s.find("GPIOA.ODR")[1].fields) == 16  # but one bit per pin stays separate
    assert s.find("USART1.DR")[1].read_side_effect and not s.find("USART1.BRR")[1].read_side_effect
    assert "On" in svd.decode(s.find("USART1.CR1")[1], 1 << 13)[0]
    with pytest.raises(KeyError, match="no register"):
        s.find("USART1.NOPE")


KICAD = '''(export (version "E") (components (comp (ref "U1") (value "STM32F407VGTx")) (comp (ref "R40") (value "510")) (comp (ref "LD4") (value "Green")))
 (nets (net (code "1") (name "/LED4") (node (ref "U1") (pin "59") (pinfunction "PD12")) (node (ref "R40") (pin "1")))
  (net (code "2") (name "Net-(LD4-A)") (node (ref "R40") (pin "2")) (node (ref "LD4") (pin "1")))))'''
PROTEL = "[\nU1\nLQFP100\nSTM32F407\n\n]\n[\nR40\n0603\n510\n\n]\n(\nLED4\nU1-59\nR40-1\n)\n"


def test_netlists(tmp_path):
    (tmp_path / "a.net").write_text(KICAD)
    (tmp_path / "b.net").write_text(PROTEL)
    n = netlist.load(tmp_path / "a.net")
    assert "R40.1 [510]" in netlist.query(n, "PD12") and "R40.1" in netlist.query(n, "U1.PD12") and "LD4.1" in netlist.query(n, "R40")
    assert "R40.1 [510]" in netlist.query(netlist.load(tmp_path / "b.net"), "U1-59")
    (tmp_path / "c.net").write_text("something else")
    with pytest.raises(ValueError):
        netlist.load(tmp_path / "c.net")


def test_profile_round_trip(project):
    profile.update({"chip": "STM32F407VG", "halt_ok": "false", "safety_notes": 'PA8 "motor" é \\ #1', "serial_baud": "9600"})
    assert profile.load() == {"chip": "STM32F407VG", "halt_ok": False, "safety_notes": 'PA8 "motor" é \\ #1', "serial_baud": 9600}
    assert "chip" not in profile.update({"chip": ""})
    with pytest.raises(ValueError):
        profile.update({"nonsense": "1"})


def test_espressif_style_manual(tmp_path):
    make_pdf(tmp_path / "esp32-c3_technical_reference_manual_en.pdf", [
        ("1 ESP-RISC-V CPU", 0, ["Register 1.5. mstatus (0x300)", "MIE Global machine-mode interrupt enable. (R/W)"]),
        ("5 IO MUX and GPIO Matrix", 0, ["Register 5.1. GPIO_OUT_REG (0x0004)", "GPIO_OUT_DATA_ORIG GPIO output value. (R/W/SS)",
                                          "Register 5.9. GPIO_PINn_REG (n: 0-21) (0x0074+4*n)", "GPIO_PINn_PAD_DRIVER Configures the pin. (R/W)"]),
        ("6 Reset and Clock", 0, ["See GPIO_OUT_REG (page 2) for the output."])])
    make_pdf(tmp_path / "gd32vf103.pdf", [("7.5.1. Port control register 0 (GPIOx_CTL0, x=A..E)", 0, [
        "7.5.1. Port control register 0 (GPIOx_CTL0, x=A..E)", "Address offset: 0x00"])])
    db = docs.connect(tmp_path / "d.sqlite")
    docs.ingest(db, tmp_path / "esp32-c3_technical_reference_manual_en.pdf")
    docs.ingest(db, tmp_path / "gd32vf103.pdf", kind="reference")
    find = lambda q: [(r["doc"][:5], r["page"]) for r in docs.find_register(db, q, "ESP32-C3")]
    assert find("GPIO.OUT") == find("GPIO_OUT_REG") == [("esp32", 2)]
    assert find("GPIO.PIN7") == [("esp32", 2)]
    assert find("mstatus") == [("esp32", 1)]
    assert find("GPIOB.CTL0") == [("gd32v", 1)]
