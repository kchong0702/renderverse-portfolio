import io
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pypdfium2
import pytest
from fpdf import FPDF
from PIL import Image, ImageDraw

from src.features.import_document.enums import Trait
from src.features.import_document.layout import extract_photo, suggest_look

TEMPLATES = Path(__file__).parents[5] / "packages/document-renderer/templates"


def _write(pdf: FPDF, x: float, *texts: str, top: float = 30) -> None:
    """Writes each text on a line of its own at x mm, from top down"""
    for number, text in enumerate(texts):
        pdf.set_xy(x, top + number * 8)
        pdf.cell(text=text)


def _resume(draw: Callable[[FPDF], None], font: str = "Helvetica") -> bytes:
    """A one-page résumé, its name and lines 70 mm in, written over what draw adds"""
    pdf = FPDF()
    pdf.add_page()
    draw(pdf)
    pdf.set_font(font, size=22)
    pdf.set_xy(70, 10)
    pdf.cell(text="Ada Lovelace")
    pdf.set_text_color(0, 0, 0)
    pdf.set_font(font, size=11)
    _write(pdf, 70, "Experience", "Engineer, Acme", "Built the engine", "Skills")
    return bytes(pdf.output())


def _plain(pdf: FPDF) -> None:
    """Adds nothing"""


def _ruled_and_coloured(pdf: FPDF) -> None:
    """Rules under two headings and a blue name"""
    pdf.line(10, 37, 200, 37)
    pdf.line(10, 61, 200, 61)
    pdf.set_text_color(0, 79, 144)


def _two_columns(pdf: FPDF) -> None:
    """A right-hand column as long as the main one"""
    pdf.set_font("Helvetica", size=11)
    _write(pdf, 140, "Languages", "English", "French", "Python")


def _band(pdf: FPDF, left: bool) -> None:
    """A coloured band down the left or right with a column of its own"""
    pdf.set_fill_color(31, 78, 121)
    pdf.rect(0 if left else 150, 0, 60, 297, style="F")
    pdf.set_font("Helvetica", size=11)
    _write(pdf, 5 if left else 155, "Contact", "ada@example.com", "London")


def _strips(pdf: FPDF) -> None:
    """Tinted strips behind two headings"""
    pdf.set_fill_color(230, 242, 240)
    pdf.rect(8, 27, 190, 6, style="F")
    pdf.rect(8, 51, 190, 6, style="F")


def _photo(pdf: FPDF, left: bool) -> None:
    """A photo at the top left or right"""
    pdf.image(Image.new("RGB", (90, 90), (120, 140, 160)), 10 if left else 170, 5, 30)


@pytest.mark.parametrize(
    ("draw", "font", "template", "columns", "traits"),
    [
        pytest.param(_plain, "Helvetica", "classic", 1, [], id="classic"),
        pytest.param(
            _ruled_and_coloured,
            "Helvetica",
            "classic",
            1,
            [Trait.RULED_HEADINGS, Trait.COLOURED_NAME],
            id="classic-ruled-coloured",
        ),
        pytest.param(_plain, "Times", "serif", 1, [Trait.SERIF_FONT], id="serif"),
        pytest.param(
            _strips, "Helvetica", "compact", 1, [Trait.TINTED_HEADINGS], id="compact"
        ),
        pytest.param(
            _two_columns, "Helvetica", "classic-two-column", 2, [], id="two-column"
        ),
        pytest.param(
            partial(_band, left=True),
            "Helvetica",
            "sidebar-band",
            2,
            [Trait.ACCENT_BAND],
            id="sidebar-band",
        ),
        pytest.param(
            partial(_band, left=False),
            "Helvetica",
            "sidebar-band-right",
            2,
            [Trait.ACCENT_BAND],
            id="sidebar-band-right",
        ),
        pytest.param(
            partial(_photo, left=False),
            "Helvetica",
            "photo-header",
            1,
            [Trait.PHOTO],
            id="photo-header",
        ),
        pytest.param(
            partial(_photo, left=True),
            "Helvetica",
            "photo-header-left",
            1,
            [Trait.PHOTO],
            id="photo-header-left",
        ),
    ],
)
def test_a_layout_suggests_the_template_closest_to_it(
    draw: Callable[[FPDF], None],
    font: str,
    template: str,
    columns: int,
    traits: list[Trait],
):
    suggestion = suggest_look(_resume(draw, font))

    assert (suggestion.template, suggestion.columns, suggestion.traits) == (
        template,
        columns,
        traits,
    )
    assert (TEMPLATES / f"{template}.yaml").is_file()


def test_suggestions_cover_every_template_document_renderer_has():
    assert {path.stem for path in TEMPLATES.glob("*.yaml")} == {
        "classic",
        "classic-two-column",
        "serif",
        "compact",
        "sidebar-band",
        "sidebar-band-right",
        "photo-header",
        "photo-header-left",
    }


def test_the_photo_is_taken_from_the_first_page_as_a_png():
    photo = extract_photo(_resume(partial(_photo, left=False)))

    assert photo is not None
    image = Image.open(io.BytesIO(photo))
    assert image.format == "PNG"
    assert abs(image.width - image.height) <= 2
    red, green, blue = image.convert("RGB").getpixel(
        (image.width // 2, image.height // 2)
    )
    assert max(abs(red - 120), abs(green - 140), abs(blue - 160)) < 8
    assert extract_photo(_resume(_plain)) is None


def test_a_photo_on_a_huge_page_is_taken_without_rendering_the_page():
    pdf = FPDF(format=(1700, 1700))
    pdf.add_page()
    pdf.image(Image.new("RGB", (90, 90), (120, 140, 160)), 10, 10, 20)
    pdf.set_font("Helvetica", size=11)
    pdf.set_xy(40, 10)
    pdf.cell(text="Ada Lovelace")

    photo = extract_photo(bytes(pdf.output()))

    assert photo is not None
    assert max(Image.open(io.BytesIO(photo)).size) <= 1024


def _photo_page(x: float, y: float, side: float = 60) -> bytes:
    """An A4 page in points with a red photo of side points at x, y and a name"""
    pdf = FPDF(unit="pt")
    pdf.add_page()
    pdf.image(Image.new("RGB", (100, 100), (200, 30, 30)), x, y, side, side)
    pdf.set_font("Helvetica", size=11)
    pdf.set_xy(300, 300)
    pdf.cell(text="Ada Lovelace")
    return bytes(pdf.output())


def _boxed(
    pdf: bytes,
    crop: tuple[float, float, float, float] | None = None,
    media: tuple[float, float, float, float] | None = None,
    rotate: int = 0,
) -> bytes:
    """The PDF with its first page's MediaBox, CropBox or rotation changed"""
    document = pypdfium2.PdfDocument(pdf)
    page = document[0]
    if media:
        page.set_mediabox(*media)
    if crop:
        page.set_cropbox(*crop)
    page.set_rotation(rotate)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    "pdf",
    [
        pytest.param(_boxed(_photo_page(100, 100), crop=(20, 20, 575, 822)), id="crop"),
        pytest.param(_boxed(_photo_page(100, 100), crop=(50, 0, 595, 842)), id="left"),
        pytest.param(
            _boxed(_photo_page(100, 100), media=(-100, -100, 595, 842)), id="media"
        ),
        pytest.param(_boxed(_photo_page(100, 100), rotate=90), id="rotated"),
    ],
)
def test_the_whole_photo_comes_back_whatever_the_pages_boxes(pdf: bytes):
    photo = extract_photo(pdf)

    assert photo is not None
    image = Image.open(io.BytesIO(photo)).convert("RGB")
    assert image.size == (100, 100)
    assert set(image.get_flattened_data()) == {(200, 30, 30)}


@pytest.mark.parametrize(
    "pdf",
    [
        pytest.param(_photo_page(700, 30), id="past-the-right-edge"),
        pytest.param(_photo_page(30, 900), id="past-the-bottom"),
        pytest.param(
            _boxed(_photo_page(10, 10, 45), crop=(100, 100, 495, 742)),
            id="outside-the-crop",
        ),
    ],
)
def test_an_image_off_the_visible_page_is_no_photo(pdf: bytes):
    assert extract_photo(pdf) is None


def test_a_clipped_photo_comes_back_as_only_what_the_page_shows():
    pdf = FPDF(unit="pt")
    pdf.add_page()
    with pdf.rect_clip(100, 100, 80, 80):
        pdf.image(Image.new("RGB", (100, 100), (200, 30, 30)), 0, 0, 400, 400)
    pdf.set_font("Helvetica", size=11)
    pdf.set_xy(100, 250)
    pdf.cell(text="Ada Lovelace")

    photo = extract_photo(bytes(pdf.output()))

    assert photo is not None
    image = Image.open(io.BytesIO(photo)).convert("RGB")
    assert image.size == (20, 20)
    assert set(image.get_flattened_data()) == {(200, 30, 30)}


def test_a_photo_keeps_its_transparency():
    circle = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(circle).ellipse((0, 0, 99, 99), fill=(200, 30, 30, 255))
    pdf = FPDF(unit="pt")
    pdf.add_page()
    pdf.image(circle, 100, 100, 60, 60)

    photo = extract_photo(bytes(pdf.output()))

    assert photo is not None
    image = Image.open(io.BytesIO(photo))
    assert image.getpixel((0, 0))[3] == 0
    assert image.getpixel((50, 50)) == (200, 30, 30, 255)
