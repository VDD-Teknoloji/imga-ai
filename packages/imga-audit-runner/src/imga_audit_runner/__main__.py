import logging
from collections.abc import AsyncIterator

from aiohttp import web

from .app import create_control_app
from .config import Config
from .jobs import JobManager
from .llm_proxy import create_proxy_app


def main() -> None:
    config = Config.from_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    jobs = JobManager(config)
    app = create_control_app(config, jobs)

    async def listeners(_: web.Application) -> AsyncIterator[None]:
        jobs.recover()
        proxy = web.AppRunner(
            create_proxy_app(config, lambda: jobs.current_access),
            access_log=None,
            handler_cancellation=True,
        )
        try:
            await proxy.setup()
            await web.TCPSite(proxy, "127.0.0.1", config.proxy_port).start()
            yield
        finally:
            try:
                await jobs.close()
            finally:
                await proxy.cleanup()

    app.cleanup_ctx.append(listeners)
    web.run_app(
        app, host="0.0.0.0", port=config.control_port, access_log=None, handler_cancellation=True
    )


if __name__ == "__main__":
    main()
