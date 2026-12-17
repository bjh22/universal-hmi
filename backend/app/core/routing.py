"""
Route class that commits the request's database session before the response
is sent.

FastAPI (0.118+) runs the cleanup code of `yield` dependencies such as
`get_db` *after* the response has been sent. Without this route class, a
write request (delete a tag, load a project, ...) answers 2xx before its
changes are committed, and the frontend's immediate re-fetch can still read
the old data. That is why some views only updated after leaving and coming
back, or after a page refresh.

Every APIRouter in the app uses this class:

    router = APIRouter(prefix="/api/tags", route_class=CommitBeforeResponseRoute)

If the handler raises, nothing is committed here and get_db rolls back as
before. If the commit itself fails, the error propagates and the client gets
an error response instead of a success for a change that was not saved.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute


class CommitBeforeResponseRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handler_with_commit(request: Request) -> Response:
            response = await handler(request)
            session = getattr(request.state, "db_session", None)
            if session is not None:
                await session.commit()
            return response

        return handler_with_commit
