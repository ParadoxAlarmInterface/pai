import asyncio

from construct import Container
import pytest

from paradox.lib.async_message_manager import AsyncMessageManager, EventMessageHandler
from paradox.lib.handlers import PersistentHandler


@pytest.mark.asyncio
async def test_persistent_handler(mocker):
    cb = mocker.MagicMock()
    msg1 = Container()
    msg2 = Container()

    handler = PersistentHandler(cb)

    mm = AsyncMessageManager()
    mm.register_handler(handler)

    assert len(mm.handler_registry) == 1

    task1 = mm.schedule_message_handling(msg1)
    await task1
    task2 = mm.schedule_message_handling(msg2)
    await task2

    assert task1.done()
    assert task2.done()

    assert cb.call_count == 2
    cb.assert_has_calls([mocker.call(msg1), mocker.call(msg2)])

    assert len(mm.handler_registry) == 1


@pytest.mark.asyncio
async def test_handler_unregister(mocker):
    cb = mocker.MagicMock()

    h_name = "removable"
    handler = PersistentHandler(cb, name=h_name)

    mm = AsyncMessageManager()
    mm.register_handler(handler)

    assert len(mm.handler_registry) == 1

    mm.deregister_handler(h_name)

    assert len(mm.handler_registry) == 0


@pytest.mark.asyncio
async def test_wait_for_raw_message(mocker):
    loop = asyncio.get_event_loop()
    msg = Container()

    mm = AsyncMessageManager()

    task1 = loop.create_task(mm.wait_for_message())
    s = mm.schedule_message_handling(msg)

    assert await task1 == msg
    assert task1.done()
    assert s.done()

    assert len(mm.handler_registry) == 0


@pytest.mark.asyncio
async def test_wait_for_message(mocker):
    loop = asyncio.get_event_loop()
    msg = Container()

    mm = AsyncMessageManager()

    task1 = loop.create_task(mm.wait_for_message())
    s = mm.schedule_message_handling(msg)

    assert await task1 == msg
    assert task1.done()
    assert s.done()

    assert len(mm.handler_registry) == 0


@pytest.mark.asyncio
async def test_handler_exception(mocker):
    msg = Container(
        fields=Container(
            value=Container(
                po=Container(command=0xE), event_source=0xFF, event=Container()
            )
        )
    )

    mm = AsyncMessageManager()
    eh = EventMessageHandler(
        callback=mocker.MagicMock(side_effect=Exception("screw it"))
    )
    mm.register_handler(eh)

    with pytest.raises(Exception, match="screw it"):
        await mm.schedule_message_handling(msg)

    assert len(mm.handler_registry) == 1


@pytest.mark.asyncio
async def test_back_to_back_messages_do_not_warn_already_handled(mocker, caplog):
    import logging

    reply_msg = Container(
        fields=Container(value=Container(po=Container(command=5), address=1))
    )
    event_msg = Container(
        fields=Container(
            value=Container(
                po=Container(command=0xE), event_source=0xFF, event=Container()
            )
        )
    )

    mm = AsyncMessageManager()
    on_event = mocker.MagicMock()
    mm.register_handler(EventMessageHandler(on_event))

    waiter = asyncio.create_task(
        mm.wait_for_message(lambda m: m.fields.value.po.command == 5)
    )
    await asyncio.sleep(0)

    # Schedule both tasks before wait_for_message resumes its finally block.
    with caplog.at_level(logging.WARNING, logger="PAI"):
        t1 = mm.schedule_message_handling(reply_msg)
        t2 = mm.schedule_message_handling(event_msg)
        assert await waiter == reply_msg
        await asyncio.gather(t1, t2)

    on_event.assert_called_once_with(event_msg)
    assert "Already handled" not in caplog.text
    assert len(mm.handler_registry) == 1


@pytest.mark.asyncio
async def test_cancelled_future_handler_does_not_warn_already_handled(caplog):
    import logging

    from paradox.lib.handlers import FutureHandler, HandlerRegistry

    registry = HandlerRegistry(should_ignore_no_handlers=True)
    future_handler = FutureHandler()
    registry.append(future_handler)
    future_handler.cancel()

    with caplog.at_level(logging.WARNING, logger="PAI"):
        await registry.handle("late message")

    assert "Already handled" not in caplog.text
