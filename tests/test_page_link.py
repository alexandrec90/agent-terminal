import asyncio

from agent_terminal.page_link import PageLink, PageSocket


class FakeSocket:
    def __init__(self, fails: bool = False) -> None:
        self.closed = False
        self.fails = fails
        self.sent: list[str] = []

    async def send_str(self, data: str) -> None:
        if self.fails:
            raise ConnectionResetError("Cannot write to closing transport")
        self.sent.append(data)


def test_a_message_goes_to_the_page_connected_now():
    async def body():
        link, socket = PageLink(), FakeSocket()
        link.attach(socket)
        assert await link.send("a") is True
        assert socket.sent == ["a"]

    asyncio.run(body())


def test_nothing_is_held_for_a_page_that_never_connected():
    async def body():
        assert await asyncio.wait_for(PageLink().send("a"), 1) is False

    asyncio.run(body())


def test_a_message_waits_for_a_page_that_has_gone_to_come_back(caplog):
    async def body():
        link, old, new = PageLink(), FakeSocket(), FakeSocket()
        link.attach(old)
        link.detach(old)
        sending = asyncio.create_task(link.send("a"))
        await asyncio.sleep(0)
        assert not sending.done()
        link.attach(new)
        assert await sending is True
        assert (old.sent, new.sent) == ([], ["a"])

    with caplog.at_level("INFO"):
        asyncio.run(body())
    assert "page disconnected" in caplog.messages
    assert any(m.startswith("page reconnected after") for m in caplog.messages)


def test_a_message_that_failed_midway_is_sent_again_to_the_next_page():
    async def body():
        link, new = PageLink(), FakeSocket()
        link.attach(FakeSocket(fails=True))
        sending = asyncio.create_task(link.send("a"))
        await asyncio.sleep(0)
        link.attach(new)
        assert await sending is True
        assert new.sent == ["a"]

    asyncio.run(body())


def test_a_closed_socket_not_yet_detached_is_not_written_to():
    async def body():
        link, old = PageLink(hold_seconds=0), FakeSocket()
        link.attach(old)
        old.closed = True
        assert await link.send("a") is False
        assert old.sent == []

    asyncio.run(body())


def test_a_page_that_stays_away_has_its_messages_dropped():
    async def body():
        link, socket = PageLink(hold_seconds=0.01), FakeSocket()
        link.attach(socket)
        link.detach(socket)
        assert await link.send("waited, then dropped") is False
        assert await link.send("dropped at once") is False

    asyncio.run(body())


def test_the_old_socket_ending_late_leaves_the_new_page_connected():
    async def body():
        link, old, new = PageLink(), FakeSocket(), FakeSocket()
        link.attach(old)
        link.attach(new)
        link.detach(old)
        assert await link.send("a") is True
        assert new.sent == ["a"]

    asyncio.run(body())


def test_any_socket_with_closed_and_send_str_is_a_page_socket():
    # PageSocket is structural: mypy checks this assignment, and the link sends through it.
    async def body():
        socket: PageSocket = FakeSocket()
        link = PageLink()
        link.attach(socket)
        assert socket.closed is False
        assert await link.send("a") is True

    asyncio.run(body())
