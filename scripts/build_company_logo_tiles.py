"""Build stored 256px white logo tiles from reviewed local sources; never fetch URLs."""
from pathlib import Path

from PIL import Image, ImageChops

from job_bot.company_sources.logos import COMPANY_LOGOS

ASSET_ROOT = Path(__file__).resolve().parents[1] / 'job_bot/company_sources/logo_assets'
SIZE = 256
PADDING = 32


def build_tile(source: Path) -> Image.Image:
    original = Image.open(source).convert('RGBA')
    white = Image.new('RGBA', original.size, 'white')
    white.alpha_composite(original)
    image = white.convert('RGB')
    # Trim only empty/near-white exterior space; preserve artwork and proportions.
    difference = ImageChops.difference(image, Image.new('RGB', image.size, 'white'))
    mask = difference.convert('L').point(lambda value: 255 if value > 20 else 0)
    bounds = mask.getbbox()
    if bounds is None:
        raise ValueError(f'{source.name}: no visible mark on white; choose a dark official variant')
    image = image.crop(bounds)
    scale = min((SIZE - 2 * PADDING) / image.width, (SIZE - 2 * PADDING) / image.height)
    image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
    # Resampling can make thin tips nearly white. Center the visible rendered mark,
    # while retaining the full resized image and its anti-aliased exterior pixels.
    difference = ImageChops.difference(image, Image.new('RGB', image.size, 'white'))
    visible = difference.convert('L').point(lambda value: 255 if value > 20 else 0).getbbox()
    if visible is None:
        raise ValueError(f'{source.name}: no visible mark after resizing')
    left, top, right, bottom = visible
    tile = Image.new('RGB', (SIZE, SIZE), 'white')
    tile.paste(image, ((SIZE - left - right) // 2, (SIZE - top - bottom) // 2))
    return tile


def main():
    for source_id in COMPANY_LOGOS:
        key = source_id.removeprefix('company_api_')
        originals = list((ASSET_ROOT / 'originals').glob(f'{key}.*'))
        originals = [path for path in originals if path.suffix in {'.png', '.jpg'}]
        if len(originals) != 1:
            raise ValueError(f'{key}: expected one reviewed raster original, got {len(originals)}')
        build_tile(originals[0]).save(ASSET_ROOT / f'{key}.png', optimize=True)
    print(f'Built {len(COMPANY_LOGOS)} centered, opaque white logo tiles.')


if __name__ == '__main__':
    main()
