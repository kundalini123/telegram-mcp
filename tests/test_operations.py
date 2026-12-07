import pytest
from telegram_mcp.operations import register_operations
from telegram_mcp.tools import GotdError


class FakeMCP:
    def __init__(self): self.functions = {}
    def tool(self, **kwargs):
        def register(fn):
            self.functions[fn.__name__] = fn
            return fn
        return register


class Runner:
    def __init__(self): self.calls = []
    def get_message(self, peer, message_id):
        return {"id": message_id}
    def _run(self, command):
        self.calls.append(command)
        return {'ok': True}


def test_access_and_owner_approval():
    app, runner, scopes, approvals = FakeMCP(), Runner(), set(), []
    def require(scope):
        if scope not in scopes: raise PermissionError(scope)
    def confirm(name, args, code):
        approvals.append((name, args, code))
        if code != 'accepted': raise PermissionError('approval required')
    register_operations(app, runner, require, confirm)
    delete = app.functions['telegram_delete_message']
    with pytest.raises(PermissionError): delete('@user', 12)
    assert not approvals and not runner.calls
    scopes.add('telegram:manage')
    with pytest.raises(PermissionError): delete('@user', 12)
    assert not runner.calls
    delete('@user', 12, 'accepted')
    assert approvals[-1][1] == {'peer':'@user','message_id':12}
    assert runner.calls == [['delete','--yes','--','@user','12']]


def test_fixed_command_arguments_and_no_injection():
    app, runner = FakeMCP(), Runner()
    register_operations(app, runner, lambda _: None, lambda *_: None)
    app.functions['telegram_reply']('@bob', 5, '--global')
    assert runner.calls[-1] == ['reply','--','@bob','5','--global']
    app.functions['telegram_directory']('chat_full', '@bob')
    assert runner.calls[-1] == ['chat','full','--','@bob']
    app.functions['telegram_poll']('@bob', '--help', ['a','b'])
    assert runner.calls[-1] == ['poll','create','--','@bob','--help','a','b']
    with pytest.raises(ValueError): app.functions['telegram_chat_action']('@bob', 'delete-history')
    with pytest.raises(ValueError): app.functions['telegram_moderate']('@bob', '--yes', 'ban')
    with pytest.raises(ValueError): app.functions['telegram_schedule_message']('@bob','hi','2026-01-01')


def test_mutation_error_is_redacted_and_never_retried():
    class Failing:
        calls = 0
        def _run(self, cmd):
            self.calls += 1
            raise GotdError('private error')
    app, runner = FakeMCP(), Failing()
    register_operations(app, runner, lambda _:None, lambda *_:None)
    with pytest.raises(GotdError, match='Check state before retrying') as error:
        app.functions['telegram_reply']('me', 1, 'hi')
    assert 'private error' not in str(error.value)
    assert runner.calls == 1


def test_stage_filters_discovery_and_existing_scope_stays_narrow():
    first, second, third = FakeMCP(), FakeMCP(), FakeMCP()
    runner = Runner()
    for app, stage in [(first, 1), (second, 2), (third, 3)]:
        register_operations(app, runner, lambda _:None, lambda *_:None, stage=stage)
    assert set(first.functions) == {'telegram_directory'}
    assert 'telegram_reply' in second.functions
    assert 'telegram_delete_message' not in second.functions
    assert 'telegram_delete_message' in third.functions
    assert 'telegram_remove_reaction' in second.functions
    assert 'telegram_scheduled_delete' in third.functions
    with pytest.raises(ValueError):
        register_operations(FakeMCP(), runner, lambda _:None, lambda *_:None, stage=4)
