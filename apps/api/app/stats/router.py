"""HTTP routes of the ``stats`` domain. Thin: parse, call a service, respond."""

from datetime import date
from typing import Annotated
from uuid import UUID
from zoneinfo import available_timezones

from fastapi import APIRouter, Query
from pydantic import AfterValidator

from app.core.auth import CurrentUserDep
from app.core.db import SessionDep
from app.core.paging import PageParamsDep
from app.stats import services
from app.stats.schemas import WinRatePage, WinRateRowOut

router = APIRouter(prefix="/stats", tags=["stats"])

_FIRST_DATE, _LAST_DATE = date(1970, 1, 1), date(9998, 12, 31)


def _time_zone(name: str) -> str:
    if name not in available_timezones():
        raise ValueError("unknown time zone")
    return name


@router.get("/win-rates", summary="Win rates by player, deck or commander")
async def win_rates(
    *,
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    group_by: services.WinRateGroup,
    playgroup_id: Annotated[
        UUID | None, Query(description="Omit for all the caller's playgroups.")
    ] = None,
    date_from: Annotated[date | None, Query(alias="from", ge=_FIRST_DATE, le=_LAST_DATE)] = None,
    date_to: Annotated[date | None, Query(alias="to", ge=_FIRST_DATE, le=_LAST_DATE)] = None,
    tz: Annotated[
        str,
        AfterValidator(_time_zone),
        Query(description="IANA time zone of `from` and `to`."),
    ] = "UTC",
    sort: services.WinRateSort = "win_rate",
) -> WinRatePage:
    """Finished games with saved results only. `from` and `to` are inclusive end dates.

    `sort` is `win_rate` or `games` (highest first) or `name` (A to Z); ties are ordered by row
    id. A seat without the grouped value (no deck, unknown commander) is in no row.

    Errors: 403 `forbidden` (not an active member of `playgroup_id`, or no such playgroup); 422
    `invalid_cursor` or `validation_error`.
    """
    result = await services.list_win_rates(
        session,
        user_id=user.id,
        group_by=group_by,
        playgroup_id=playgroup_id,
        date_from=date_from,
        date_to=date_to,
        time_zone=tz,
        sort=sort,
        params=params,
    )
    return WinRatePage(
        items=[WinRateRowOut.model_validate(row) for row in result.items],
        next_cursor=result.next_cursor,
        time_zone=result.time_zone,
    )
