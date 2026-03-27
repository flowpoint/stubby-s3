# stubby-s3

This is 100% vibecoded with gpt 5.4 and codex cli.

`stubby-s3` is a small single-node S3-compatible object storage server built with FastAPI, SQLite, and ordinary files on disk. Object bytes never live in SQLite. Uploads stream to temporary files, then atomically move into place.

## Supported API subset

Implemented path-style operations:

- `PUT /{bucket}` create bucket
- `DELETE /{bucket}` delete an empty bucket
- `GET /{bucket}` list objects v1
- `GET /{bucket}?list-type=2` list objects v2
- `PUT /{bucket}/{key}` put object
- `GET /{bucket}/{key}` get object
- `HEAD /{bucket}/{key}` head object
- `DELETE /{bucket}/{key}` delete object
- Multipart upload: create, upload part, complete, abort
- Single byte-range GETs: `bytes=start-end`, `bytes=start-`, `bytes=-suffix`
- Auth modes: `required` (default), `optional`, `disabled`
- AWS SigV4 header authentication for service `s3` when enabled

## Known limitations

- Path-style routing only. Virtual-hosted bucket names are not implemented.
- Header-based SigV4 only. No presigned URLs.
- No ACLs, bucket policies, IAM, versioning, replication, lifecycle rules, or encryption.
- Only single-range GET responses are supported.
- No `aws-chunked` streaming-signature uploads.
- ListObjectsV2 is intentionally small; delimiter handling is basic and optimized for compatibility, not huge namespace scans.
- ListObjects V1 is implemented for compatibility, including `marker`, `delimiter`, `max-keys`, and `encoding-type=url`.
- `auth_mode=disabled` ignores `Authorization`, `x-amz-date`, and `x-amz-content-sha256` headers entirely.

## Layout

- `stubby_s3/app.py`: FastAPI app and S3 routes
- `stubby_s3/auth.py`: SigV4 parsing and verification
- `stubby_s3/db.py`: SQLite schema and queries
- `stubby_s3/storage.py`: streamed file writes, file reads, multipart assembly
- `stubby_s3/main.py`: CLI for serving and access-key management
- `tests/`: focused API, auth, multipart, and boto3 compatibility tests

## Running locally

Install dependencies:

```bash
pip install -e '.[dev]'
```

Create credentials and start the server:

```bash
stubby-s3 create-access-key --data-dir ./data
stubby-s3 serve --data-dir ./data --host 127.0.0.1 --port 9000 --region us-east-1 --auth-mode required
```

Anonymous or mixed access:

```bash
stubby-s3 serve --data-dir ./data --auth-mode optional
stubby-s3 serve --data-dir ./data --auth-mode disabled
```

State lives under `./data/`:

- `stubby.db`: SQLite metadata and access keys
- `objects/`: object files
- `multipart/`: staged multipart parts
- `tmp/`: in-progress uploads and assembly files

Environment overrides:

- `STUBBY_S3_DATA_DIR`
- `STUBBY_S3_BIND`
- `STUBBY_S3_REGION`
- `STUBBY_S3_MAX_CLOCK_SKEW`
- `STUBBY_S3_AUTH_MODE`

## AWS CLI example

```bash
export AWS_ACCESS_KEY_ID=STUB...
export AWS_SECRET_ACCESS_KEY=...
aws --endpoint-url http://127.0.0.1:9000 s3api create-bucket --bucket demo-bucket
aws --endpoint-url http://127.0.0.1:9000 s3api put-object --bucket demo-bucket --key hello.txt --body ./hello.txt
aws --endpoint-url http://127.0.0.1:9000 s3api get-object --bucket demo-bucket --key hello.txt ./out.txt
aws --endpoint-url http://127.0.0.1:9000 s3api list-objects-v2 --bucket demo-bucket
```

## boto3 example

```python
import boto3
from botocore.config import Config

s3 = boto3.client(
    "s3",
    region_name="us-east-1",
    endpoint_url="http://127.0.0.1:9000",
    aws_access_key_id="STUB...",
    aws_secret_access_key="...",
    config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
)

s3.create_bucket(Bucket="demo-bucket")
s3.put_object(Bucket="demo-bucket", Key="hello.txt", Body=b"hello")
print(s3.get_object(Bucket="demo-bucket", Key="hello.txt")["Body"].read())
```

## Testing

```bash
pytest
```
