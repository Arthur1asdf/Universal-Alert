"""White tile geometry and self-contained thumbnail uploads."""
from io import BytesIO
from types import SimpleNamespace

import discord
from PIL import Image, ImageChops
import pytest

from job_bot.company_logo_cards import ASSET_ROOT, company_logo_tile, logo_attachments, thumbnail_matches
from job_bot.company_sources.logos import COMPANY_LOGOS
from scripts.build_company_logo_tiles import build_tile


@pytest.mark.parametrize('logo', COMPANY_LOGOS.values(), ids=lambda logo: logo.company_name)
def test_every_logo_has_opaque_white_background_centered_art_and_padding(logo):
    tile = company_logo_tile(logo.company_name)
    image = Image.open(BytesIO(tile.data))
    assert image.mode == 'RGB' and image.size == (256, 256)
    assert all(image.getpixel(point) == (255, 255, 255) for point in [(0, 0), (255, 255), (255, 0), (0, 255)])
    diff = ImageChops.difference(image, Image.new('RGB', image.size, 'white'))
    bounds = diff.convert('L').point(lambda x: 255 if x > 20 else 0).getbbox()
    left, top, right, bottom = bounds
    assert min(left, top, 256 - right, 256 - bottom) >= 30
    assert abs(left - (256 - right)) <= 3
    assert abs(top - (256 - bottom)) <= 3
    assert (right - left) * (bottom - top) > 500


def test_renderer_rejects_invisible_art_and_preserves_proportions(tmp_path):
    path = tmp_path / 'logo.png'
    Image.new('RGBA', (120, 30), 'white').save(path)
    with pytest.raises(ValueError, match='no visible mark'):
        build_tile(path)
    Image.new('RGBA', (120, 30), 'black').save(path)
    tile = build_tile(path)
    assert ImageChops.difference(tile, Image.new('RGB', tile.size, 'white')).getbbox() == (32, 104, 224, 152)


def test_renderer_centers_visible_art_despite_faint_exterior(tmp_path):
    path = tmp_path / 'faint.png'
    original = Image.new('RGB', (100, 130), 'white')
    original.paste('black', (0, 0, 100, 100))
    original.paste((240, 240, 240), (0, 100, 100, 130))
    original.save(path)
    tile = build_tile(path)
    diff = ImageChops.difference(tile, Image.new('RGB', tile.size, 'white'))
    assert diff.convert('L').point(lambda x: 255 if x > 20 else 0).getbbox() == (32, 32, 224, 224)


def test_uploads_are_fresh_for_each_copy_and_unknown_employers_are_untouched():
    embed = discord.Embed(title='Engineer')
    embed.add_field(name='Company', value='IBM')
    embed.set_footer(text='Job Bot • jobbot:0123456789abcdef0123 • DS-1')
    tile = company_logo_tile('IBM')
    for _ in range(2):
        with logo_attachments([embed]) as kwargs:
            assert kwargs['file'].fp.read() == tile.data
            assert embed.thumbnail.url == tile.url
    embed.set_field_at(0, name='Company', value='Unknown')
    with logo_attachments([embed]) as kwargs:
        assert kwargs == {}


@pytest.mark.parametrize('code', ['DS-2', 'DS-11', 'DSJ-17', 'GH-1', 'JB-13'])
def test_aggregator_codes_do_not_receive_direct_logo_uploads(code):
    embed = discord.Embed(title='Engineer')
    embed.add_field(name='Company', value='IBM')
    embed.set_footer(text=f'Job Bot • jobbot:0123456789abcdef0123 • {code}')
    with logo_attachments([embed]) as kwargs:
        assert kwargs == {}
        assert embed.thumbnail.url is None


def test_idempotence_requires_matching_message_attachment_not_just_filename():
    tile = company_logo_tile('IBM')
    embed = discord.Embed()
    url = f'https://cdn.discordapp.com/attachments/1/2/{tile.filename}'
    embed.set_thumbnail(url=url+'?ex=abc&is=def&hm=ghi')
    assert not thumbnail_matches(embed, tile, [])
    attachment = SimpleNamespace(filename=tile.filename, url=url+'?ex=other')
    assert thumbnail_matches(embed, tile, [attachment])
    embed.set_thumbnail(url='https://example.com/' + tile.filename)
    assert not thumbnail_matches(embed, tile, [attachment])


def test_discord_hidden_embed_upload_is_verified_by_channel_hash_and_dimensions():
    tile = company_logo_tile('IBM')
    embed = discord.Embed.from_dict({'thumbnail': {
        'url': f'https://cdn.discordapp.com/attachments/123/456/{tile.filename}?ex=signed',
        'width': 256, 'height': 256,
    }})
    assert thumbnail_matches(embed, tile, [], channel_id=123)
    assert not thumbnail_matches(embed, tile, [], channel_id=999)
    assert not thumbnail_matches(embed, tile, [])
    embed._thumbnail['width'] = 100
    assert not thumbnail_matches(embed, tile, [], channel_id=123)
