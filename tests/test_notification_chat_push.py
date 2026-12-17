import datetime

from app.modules.chat.models import ChatMemberState
from app.modules.chat.chat_push import should_notify as _should_notify


def test_group_mentions_and_do_not_disturb():
    state = ChatMemberState(room_id="grp", account_id="usr", notify_level=1)
    assert not _should_notify("group", state, False)
    assert _should_notify("group", state, True)
    state.break_until = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    assert not _should_notify("direct", state, True)
    state.break_until = None
    state.notify_level = 0
    assert not _should_notify("direct", state, True)
