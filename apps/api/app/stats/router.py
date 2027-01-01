"""HTTP routes of the ``stats`` domain. None yet: the win-rate API is S-7.1.2."""

from fastapi import APIRouter

router = APIRouter(prefix="/stats", tags=["stats"])
