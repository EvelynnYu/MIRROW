"""Read-only media book, backed by the original Wander nodes."""
import asyncio
from fastapi import APIRouter, HTTPException, Query, Response
from wander_manager.essays import read

router = APIRouter(prefix='/essays', tags=['wander'])


@router.get('')
async def list_essays(response: Response, query: str = '', date: str = '', limit: int = Query(30, ge=1, le=100),
                      offset: int = Query(0, ge=0)):
    response.headers['Cache-Control'] = 'no-store'
    return await asyncio.to_thread(read, query=query, date=date, limit=limit, offset=offset)


@router.get('/{essay_id}')
async def get_essay(essay_id: str, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    item = await asyncio.to_thread(read, event_id=essay_id)
    if item is None:
        raise HTTPException(404, '随笔不存在')
    return item
