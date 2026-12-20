from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import discord
import pytest

from scripts.post_x_digest import PRODUCTION_CHANNEL, make_card, publish, run


def item(kind='hiring'):
    return dict(kind=kind, url='https://x.com/builder/status/123?s=20' if kind != 'follow' else 'https://x.com/Builder',
                reason='Apply because Builder is hiring engineers for its New York team.', follow_confirmed=True)


def counts():
    return dict(history_messages=0, duplicates=0, would_send=0, send_calls=0, confirmed=0)


def message(card=None, author=7, content='', reference=None, id=9):
    return SimpleNamespace(id=id, author=SimpleNamespace(id=author), webhook_id=None,
                           content=content, reference=reference, embeds=[card] if card else [],
                           jump_url=f'https://discord.com/channels/1/2/{id}', edit=AsyncMock())


def channel(history_items=(), error=None):
    messages = list(history_items)
    async def history(**kwargs):
        assert kwargs == {'limit': None, 'oldest_first': True}
        for entry in list(messages):
            yield entry
        if error:
            raise error
    async def send(**kwargs):
        ref = kwargs.get('reference')
        sent = message(kwargs.get('embed'), content=kwargs.get('content', ''),
                       reference=SimpleNamespace(message_id=ref.id) if ref else None, id=100+len(messages))
        messages.append(sent)
        return sent
    async def fetch(id):
        return next(m for m in messages if m.id == id)
    return SimpleNamespace(history=history, send=AsyncMock(side_effect=send), fetch_message=AsyncMock(side_effect=fetch))


def test_minimal_card_and_canonical_identity():
    bulletin = make_card(item())
    assert bulletin.marker == 'x-digest:v1:hiring:123'
    assert bulletin.url == 'https://x.com/builder/status/123'
    assert bulletin.card.title == 'Why apply'
    assert bulletin.card.description == item()['reason']
    assert not bulletin.card.fields and not bulletin.card.footer.text and not bulletin.card.url
    assert make_card(item('follow')).marker == 'x-digest:v1:follow:builder'
    with pytest.raises(ValueError):
        make_card({**item('follow'), 'follow_confirmed': False})


@pytest.mark.parametrize('url', ['http://x.com/a/status/1', 'https://evil.com/a/status/1',
                                'https://x.com@evil.com/a/status/1', 'https://x.com/a'])
def test_rejects_invalid_post_links(url):
    with pytest.raises(ValueError):
        make_card({**item(), 'url': url})


@pytest.mark.parametrize('reason', ['x'*241, 'two\nlines', 'Visit https://x.com', ''])
def test_bounds_public_sentence(reason):
    with pytest.raises(ValueError):
        make_card({**item(), 'reason': reason})


@pytest.mark.asyncio
async def test_separate_bare_link_and_duplicate_prevention():
    bulletin = make_card(item())
    destination = channel([message(bulletin.card, author=99)])
    result = counts()
    await publish(destination, 7, [bulletin, bulletin], apply=True, counts=result)
    assert result['confirmed'] == 1 and result['duplicates'] == 1
    first, second = destination.send.call_args_list
    assert first.kwargs['content'] == bulletin.url and 'embed' not in first.kwargs
    assert second.kwargs['embed'].description == item()['reason']
    assert 'reference' not in first.kwargs and 'reference' not in second.kwargs
    for call in (first, second):
        assert call.kwargs['allowed_mentions'].to_dict() == {'parse': []}
    destination.send.reset_mock()
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    destination.send.assert_not_called()


@pytest.mark.asyncio
async def test_history_failure_never_sends():
    destination = channel(error=RuntimeError('private response body'))
    with pytest.raises(RuntimeError):
        await publish(destination, 7, [make_card(item())], apply=True, counts=counts())
    destination.send.assert_not_called()


@pytest.mark.asyncio
async def test_dry_run_and_interrupted_pair_recovery():
    bulletin = make_card(item())
    destination = channel()
    await publish(destination, 7, [bulletin], apply=False, counts=counts())
    destination.send.assert_not_called()
    # Link reached Discord, but card did not: send only the missing card.
    destination = channel([message(content=bulletin.url)])
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    assert destination.send.call_count == 1
    assert destination.send.call_args.kwargs['embed'].description == bulletin.card.description


@pytest.mark.asyncio
async def test_legacy_card_refresh_and_missing_link():
    bulletin = make_card(item())
    legacy = discord.Embed(title='Old long title', description='Lots of evidence')
    legacy.set_footer(text=bulletin.marker)
    old = message(legacy)
    async def edit(**kwargs): old.embeds = [kwargs['embed']]
    old.edit.side_effect = edit
    destination = channel([old])
    result = counts()
    await publish(destination, 7, [bulletin], apply=True, counts=result, refresh_existing=True)
    assert result['edited'] == 1
    assert old.embeds[0].to_dict() == bulletin.card.to_dict()
    assert destination.send.call_count == 1


@pytest.mark.asyncio
async def test_environment_isolation_and_safe_operator_output(tmp_path, capsys):
    args = SimpleNamespace(environment='dev', channel_id=PRODUCTION_CHANNEL, input=tmp_path/'secret', apply=True)
    assert await run(args) == 1
    result = json.loads(capsys.readouterr().err)
    assert result['operation'] == 'validate_input'
    for key in ('expected', 'observed', 'elapsed_seconds', 'deadline_seconds', 'counts', 'cause', 'impact', 'next'):
        assert key in result
    assert 'secret' not in json.dumps(result)


@pytest.mark.asyncio
async def test_delivery_error_reports_safe_evidence(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('BOT_ENV', 'prod')
    monkeypatch.setattr('scripts.post_x_digest.LOCK_PATH', tmp_path/'test.lock')
    path = tmp_path/'batch.json'
    path.write_text(json.dumps([item()]))
    args = SimpleNamespace(environment='prod', channel_id=PRODUCTION_CHANNEL, input=path, apply=True)
    monkeypatch.setattr('scripts.post_x_digest.environment_value', lambda _: 'private-token')
    monkeypatch.setattr('scripts.post_x_digest.load_dotenv', lambda *a, **k: None)
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def login(self, token): raise RuntimeError('private-token; whole response body')
    monkeypatch.setattr('scripts.post_x_digest.discord.Client', lambda **kwargs: Client())
    assert await run(args) == 1
    output = capsys.readouterr().err
    assert 'private-token' not in output and 'whole response body' not in output
    assert json.loads(output)['operation'] == 'login'


def test_resource_is_not_mislabeled_as_hiring():
    assert make_card(item('resource')).card.title == 'Why useful'


@pytest.mark.asyncio
async def test_outreach_profile_delivery_and_recovery_without_follow():
    bulletin = make_card(dict(
        kind='outreach', url='https://twitter.com/TeamBuilder/?s=20',
        reason='Ask TeamBuilder at Example about potential backend internships and mention your job-bot project.',
    ))
    assert bulletin.url == 'https://x.com/teambuilder'
    assert bulletin.marker == 'x-digest:v1:outreach:teambuilder'
    assert bulletin.card.title == 'Why contact'
    assert not bulletin.card.fields and not bulletin.card.footer.text
    destination = channel()
    await publish(destination, 7, [bulletin], apply=False, counts=counts())
    destination.send.assert_not_called()
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    first, second = destination.send.call_args_list
    assert first.kwargs['content'] == bulletin.url
    assert second.kwargs['embed'].title == 'Why contact'
    assert 'reference' not in first.kwargs and 'reference' not in second.kwargs
    destination.send.reset_mock()
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    destination.send.assert_not_called()
    interrupted = channel([message(content=bulletin.url)])
    await publish(interrupted, 7, [bulletin], apply=True, counts=counts())
    assert interrupted.send.call_count == 1
    assert interrupted.send.call_args.kwargs['embed'].title == 'Why contact'


@pytest.mark.parametrize('url', [
    'https://x.com/builder/status/123', 'https://x.com/home',
    'https://x.com/i', 'https://evil.com/builder', 'http://x.com/builder',
])
def test_outreach_requires_account_profile(url):
    with pytest.raises(ValueError):
        make_card(dict(kind='outreach', url=url, reason='Contact Builder about internships.'))


@pytest.mark.parametrize('reason', ['x'*241, 'two\nlines', 'Visit https://x.com', ''])
def test_outreach_sentence_bounds(reason):
    with pytest.raises(ValueError):
        make_card(dict(kind='outreach', url='https://x.com/builder', reason=reason))


@pytest.mark.asyncio
async def test_recap_delivery_and_recovery():
    explanation = 'Builder released a database profiler. ' + 'It explains query costs and bottlenecks. ' * 7
    bulletin = make_card({**item('recap'), 'reason': explanation})
    assert bulletin.card.title == 'Today in tech'
    assert bulletin.card.description == explanation.strip()
    assert not bulletin.card.fields and not bulletin.card.footer.text
    destination = channel([message(content=bulletin.url)])
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    assert destination.send.call_count == 1
    assert destination.send.call_args.kwargs['embed'].title == 'Today in tech'
    destination.send.reset_mock()
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    destination.send.assert_not_called()


@pytest.mark.parametrize('reason', ['x'*601, 'two\nlines', 'Visit https://x.com', ''])
def test_recap_bounds(reason):
    with pytest.raises(ValueError):
        make_card({**item('recap'), 'reason': reason})


@pytest.mark.asyncio
async def test_legacy_card_first_pair_is_not_duplicated():
    bulletin = make_card(item())
    card = message(bulletin.card)
    link = message(content=bulletin.url, reference=SimpleNamespace(message_id=card.id), id=10)
    destination = channel([card, link])
    await publish(destination, 7, [bulletin], apply=True, counts=counts())
    destination.send.assert_not_called()
