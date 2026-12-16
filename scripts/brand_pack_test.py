"""The downloadable media pack must contain the current offline resources."""

from html.parser import HTMLParser
from pathlib import Path
from unittest import TestCase, main
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
# The shipped pack — what `npm run test:brand` (and so CI) checks.
PACKS = [(ROOT / "brand", "DossierMD-media-pack")]


class GuideLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for key, value in attrs if key in {"href", "src"} and value)


class BrandPackTest(TestCase):
    def test_archive_contains_every_current_resource(self):
        for brand, prefix in PACKS:
            with self.subTest(pack=prefix):
                files = {file.relative_to(brand) for file in brand.rglob("*") if file.is_file()}
                files.remove(Path(f"{prefix}.zip"))
                with ZipFile(brand / f"{prefix}.zip") as archive:
                    expected = {f"{prefix}/{file.as_posix()}" for file in files}
                    self.assertEqual(set(archive.namelist()), expected)
                    for file in files:
                        self.assertEqual(
                            archive.read(f"{prefix}/{file.as_posix()}"),
                            (brand / file).read_bytes(),
                            str(file),
                        )

    def test_guide_links_work_inside_the_extracted_pack(self):
        for brand, prefix in PACKS:
            with self.subTest(pack=prefix), ZipFile(brand / f"{prefix}.zip") as archive:
                parser = GuideLinks()
                parser.feed(archive.read(f"{prefix}/brand-guide.html").decode())
                for link in parser.links:
                    if link.startswith(("#", "https://")):
                        continue
                    target = link.split("#")[0]
                    self.assertIn(f"{prefix}/{target}", archive.namelist(), link)


if __name__ == "__main__":
    main()
