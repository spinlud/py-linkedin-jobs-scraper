import asyncio


def require_no_running_loop(name: str, async_name: str) -> None:
    """
    Refuse a blocking call made from inside an event loop, which it would have to stop
    :param name: str the blocking function
    :param async_name: str the function to await instead
    :return: None
    :raises RuntimeError: when an event loop is running in this thread
    """

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return

    raise RuntimeError(
        f'{name}() cannot run inside a running event loop, such as the one Jupyter runs: '
        f'await {async_name}() instead'
    )
