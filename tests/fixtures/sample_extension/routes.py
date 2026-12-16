from fastapi import APIRouter

router = APIRouter(prefix="/sample-extension", tags=["sample-extension"])


@router.get("/ping")
async def ping() -> dict[str, bool]:
    return {"sample_extension": True}
