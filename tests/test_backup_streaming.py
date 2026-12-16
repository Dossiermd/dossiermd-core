"""Emission must never materialize an offloaded document before bounding it."""

from app.services.blobstore import FsBlobStore


async def test_fs_ciphertext_can_be_read_in_bounded_chunks(tmp_path):
    store = FsBlobStore(str(tmp_path))
    raw = b"x" * 65537
    await store.put("synthetic/data.bin", raw)
    chunks = [chunk async for chunk in store.iter_chunks("synthetic/data.bin")]
    assert [len(chunk) for chunk in chunks] == [65536, 1]
    assert b"".join(chunks) == raw


async def test_s3_ciphertext_stream_closes_body_without_unbounded_read():
    import io

    from app.services.blobstore import S3BlobStore

    class Body(io.BytesIO):
        def read(self, size=-1):
            assert 0 <= size <= 65536
            return super().read(size)

    body = Body(b"x" * 65537)

    class Client:
        def get_object(self, **kwargs):
            return {"Body": body}

    store = S3BlobStore(bucket="synthetic", client=Client())
    chunks = [chunk async for chunk in store.iter_chunks("synthetic")]
    assert [len(chunk) for chunk in chunks] == [65536, 1]
    assert body.closed
