"""Typed, explicitly scoped Telegram directory and management operations."""
from datetime import datetime
from typing import Any, Callable, Literal

from .tools import GotdError, _number, _peer


def _text(value: str, maximum: int = 4096, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not empty and not value.strip()):
        raise ValueError('Invalid text')
    return value


def register_operations(mcp: Any, runner: Any, require_scope: Callable, confirm: Callable, audit: Callable | None = None, stage: int = 3) -> None:
    if type(stage) is not int or stage not in (1, 2, 3):
        raise ValueError("stage must be 1, 2, or 3")

    def tool(**options):
        def register(fn):
            first_stage = {
                'telegram_directory': 1,
                'telegram_reply': 2,
                'telegram_forward': 2,
                'telegram_reaction': 2,
                'telegram_poll': 2,
                'telegram_schedule_message': 2,
                'telegram_draft': 2,
                'telegram_remove_reaction': 2,
                'telegram_clear_draft': 2,
            }.get(fn.__name__, 3)
            return mcp.tool(**options)(fn) if stage >= first_stage else fn
        return register

    def call(scope, command, args, *, action=None, target='', confirmation=None, verify=None):
        require_scope(scope)
        if action:
            if action == 'telegram_delete_message':
                runner.get_message(target['peer'], target['message_id'])
            confirm(action, target, confirmation)
        try:
            result = runner._run(command + ['--'] + args)
        except GotdError:
            if scope == 'telegram:directory':
                raise
            try:
                result = verify() if verify is not None else None
            except GotdError:
                result = None
            if result is None:
                if audit: audit(action or command[0], target, 'unknown')
                raise GotdError('Telegram operation failed or timed out. Check state before retrying.') from None
        if audit and scope != 'telegram:directory': audit(action or command[0], target, 'success')
        return result

    @tool(annotations={'readOnlyHint': True})
    def telegram_directory(operation: Literal['resolve', 'contacts', 'search_contacts', 'search_public', 'chat', 'chat_full', 'pinned', 'participants', 'admins', 'audit_log', 'topics', 'folders', 'drafts', 'scheduled', 'invite_link'], peer: str = '', query: str = '', limit: int = 30) -> Any:
        """Read profiles, contacts, chat details, members, pinned messages and other directory data."""
        _number(limit, 'limit', 1, 100)
        if operation in ('contacts', 'folders', 'drafts'):
            commands = {'contacts':['contacts','list'], 'folders':['folders','list'], 'drafts':['drafts']}
            return call('telegram:directory', commands[operation], [])
        if operation in ('search_contacts', 'search_public'):
            return call('telegram:directory', ['contacts','search'] if operation == 'search_contacts' else ['search-public'], [_text(query, 256)])
        _peer(peer)
        commands = {'resolve':['resolve'], 'chat':['chat','get'], 'chat_full':['chat','full'], 'pinned':['pinned','--limit',str(limit)], 'participants':['participants','--limit',str(limit)], 'admins':['admins','--limit',str(limit)], 'audit_log':['recent-actions','--limit',str(limit)], 'topics':['topics','list'], 'scheduled':['schedule','list'], 'invite_link':['invite-link','show']}
        return call('telegram:directory', commands[operation], [peer])

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_reply(peer: str, message_id: int, text: str) -> Any:
        """Reply with plain text to one Telegram message."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        return call('telegram:compose', ['reply'], [p, str(mid), _text(text)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_forward(source: str, destination: str, message_id: int) -> Any:
        """Forward one message from source to destination."""
        src = _peer(source); dest = _peer(destination); mid = _number(message_id, 'message_id', 1, 2147483647)
        return call('telegram:compose', ['forward', '--from', src], [dest, str(mid)], target=dest)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_reaction(peer: str, message_id: int, emoji: str) -> Any:
        """React to a message using an emoji."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        return call('telegram:compose', ['react'], [p, str(mid), _text(emoji, 32)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_poll(peer: str, question: str, options: list[str], multiple: bool = False, public: bool = False) -> Any:
        """Send a poll with 2 to 10 options."""
        p = _peer(peer)
        if not 2 <= len(options) <= 10: raise ValueError('Poll needs 2 to 10 options')
        cmd = ['poll','create'] + (['--multiple'] if multiple else []) + (['--public'] if public else [])
        return call('telegram:compose', cmd, [p, _text(question, 300), *[_text(x, 100) for x in options]], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_schedule_message(peer: str, text: str, at: str) -> Any:
        """Schedule a message at an RFC3339 timestamp including timezone."""
        p = _peer(peer); date = datetime.fromisoformat(_text(at, 40).replace('Z', '+00:00'))
        if date.tzinfo is None: raise ValueError('Time zone is required')
        return call('telegram:compose', ['schedule','send','--at',at], [p, _text(text)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_draft(peer: str, text: str) -> Any:
        """Save a text draft in a chat."""
        p = _peer(peer)
        return call('telegram:compose', ['draft','set'], [p, _text(text)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_edit_message(peer: str, message_id: int, text: str) -> Any:
        """Edit one message authored by the connected account."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        text = _text(text)

        def verify():
            # The stock CLI can fail to decode UpdateEditMessage after Telegram applies the edit.
            current = runner.get_message(p, mid)
            return {"message_id": mid, "verified": True} if current.get("text") == text else None

        return call('telegram:manage', ['edit'], [p, str(mid), text],
                    target={"peer": p, "message_id": mid}, verify=verify)

    @tool(annotations={'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False})
    def telegram_delete_message(peer: str, message_id: int, confirmation: str = '') -> Any:
        """Delete one message for everyone after owner confirmation."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        target = {'peer':p, 'message_id':mid}
        return call('telegram:manage', ['delete','--yes'], [p, str(mid)], action='telegram_delete_message', target=target, confirmation=confirmation)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_chat_action(peer: str, action: Literal['pin', 'unpin', 'archive', 'unarchive', 'mute', 'unmute'], message_id: int | None = None) -> Any:
        """Pin or unpin one message, archive, unarchive, mute or unmute a chat."""
        p = _peer(peer)
        args = [p]
        if action in ('pin','unpin'): args.append(str(_number(message_id, 'message_id', 1, 2147483647)))
        elif message_id is not None: raise ValueError('message_id is only valid for pin and unpin')
        if action not in ('pin','unpin','archive','unarchive','mute','unmute'): raise ValueError('Invalid action')
        return call('telegram:manage', [action], args, target=p)

    @tool(annotations={'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False})
    def telegram_moderate(peer: str, user: str, action: Literal['ban', 'unban', 'promote', 'demote'], confirmation: str = '') -> Any:
        """Ban, unban, promote or demote one user. Role changes and bans require owner confirmation."""
        p = _peer(peer); u = _peer(user)
        if action not in ('ban','unban','promote','demote'): raise ValueError('Invalid action')
        target = {'peer':p, 'user':u, 'action':action}
        return call('telegram:admin', [action], [p,u], action='telegram_moderate' if action in ('ban','promote','demote') else None, target=target, confirmation=confirmation)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_set_chat_info(peer: str, field: Literal['title','about'], value: str) -> Any:
        """Change a group or channel title or description."""
        p = _peer(peer)
        if field not in ('title','about'): raise ValueError('Invalid field')
        return call('telegram:admin', ['set-title' if field == 'title' else 'set-about'], [p, _text(value, 255, empty=field=='about')], target=p)

    @tool(annotations={'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False})
    def telegram_update_profile(first_name: str | None = None, last_name: str | None = None,
                                about: str | None = None, confirmation: str = '') -> Any:
        """Update only the provided own profile fields, after owner confirmation."""
        cmd = ['profile', 'update']
        target = {}
        for field, value, size in (
            ('first_name', first_name, 64), ('last_name', last_name, 64), ('about', about, 140),
        ):
            if value is None:
                continue
            target[field] = _text(value, size, empty=field != 'first_name')
            cmd += ['--' + field.replace('_', '-'), target[field]]
        if not target:
            raise ValueError('Provide at least one profile field to update')
        return call('telegram:admin', cmd, [], action='telegram_update_profile',
                    target=target, confirmation=confirmation)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_invite(peer: str, user: str) -> Any:
        """Invite one user to a group or channel."""
        p = _peer(peer); u = _peer(user)
        return call('telegram:admin', ['invite'], [p,u], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_create_chat(title: str, kind: Literal['group','supergroup','channel']) -> Any:
        """Create an empty group, supergroup, or broadcast channel."""
        t = _text(title, 128)
        if kind not in ('group','supergroup','channel'): raise ValueError('Invalid kind')
        cmd = ['create-group'] if kind == 'group' else ['create-channel'] + (['--broadcast'] if kind == 'channel' else [])
        return call('telegram:admin', cmd, [t], target=kind)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_topic_create(peer: str, title: str) -> Any:
        """Create a topic in a forum-enabled supergroup."""
        p = _peer(peer)
        return call('telegram:admin', ['topics','create'], [p, _text(title, 128)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_folder(action: Literal['create','add_chat','remove_chat'], folder_id: int = 0, peer: str = '', title: str = '') -> Any:
        """Create a folder or add/remove a single chat."""
        if action == 'create': return call('telegram:manage', ['folders','create'], [_text(title, 64)], target='folder')
        if action not in ('add_chat','remove_chat'): raise ValueError('Invalid action')
        p = _peer(peer); fid = _number(folder_id, 'folder_id', 1, 2147483647)
        return call('telegram:manage', ['folders','add-chat' if action == 'add_chat' else 'remove-chat'], [str(fid), p], target=p)


    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_remove_reaction(peer: str, message_id: int) -> Any:
        """Remove the connected account's reaction from one message."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        return call('telegram:compose', ['unreact'], [p, str(mid)], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_clear_draft(peer: str) -> Any:
        """Clear one chat draft."""
        p = _peer(peer)
        return call('telegram:compose', ['draft', 'clear'], [p], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_invite_link_create(peer: str, title: str = '', request_approval: bool = False) -> Any:
        """Create an additional group or channel invite link."""
        p = _peer(peer); label = _text(title, 32, empty=True)
        cmd = ['invite-link', 'new']
        if label: cmd += ['--title', label]
        if request_approval: cmd.append('--request')
        return call('telegram:admin', cmd, [p], target=p)

    @tool(annotations={'readOnlyHint': False, 'idempotentHint': False})
    def telegram_topics_enable(peer: str) -> Any:
        """Enable forum topics in a supergroup."""
        p = _peer(peer)
        return call('telegram:admin', ['topics', 'enable'], [p], target=p)

    @tool(annotations={'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False})
    def telegram_scheduled_delete(peer: str, message_id: int, confirmation: str = '') -> Any:
        """Delete one scheduled message after owner confirmation."""
        p = _peer(peer); mid = _number(message_id, 'message_id', 1, 2147483647)
        target = {'peer': p, 'message_id': mid}
        return call('telegram:manage', ['schedule', 'delete'], [p, str(mid)],
                    action='telegram_scheduled_delete', target=target, confirmation=confirmation)
