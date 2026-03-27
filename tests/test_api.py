from __future__ import annotations

from xml.etree import ElementTree as ET

from .conftest import send_signed_request


def test_put_get_head_delete_object(live_server, credentials):
    create_bucket = send_signed_request(live_server, credentials, "PUT", "/demo-bucket")
    assert create_bucket.status_code == 200

    body = b"hello streamed world"
    put_object = send_signed_request(
        live_server,
        credentials,
        "PUT",
        "/demo-bucket/hello.txt",
        body=body,
        headers={"content-type": "text/plain"},
    )
    assert put_object.status_code == 200
    assert "ETag" in put_object.headers

    head_object = send_signed_request(live_server, credentials, "HEAD", "/demo-bucket/hello.txt")
    assert head_object.status_code == 200
    assert head_object.headers["content-length"] == str(len(body))
    assert head_object.headers["content-type"] == "text/plain"

    get_object = send_signed_request(live_server, credentials, "GET", "/demo-bucket/hello.txt")
    assert get_object.status_code == 200
    assert get_object.content == body

    delete_object = send_signed_request(live_server, credentials, "DELETE", "/demo-bucket/hello.txt")
    assert delete_object.status_code == 204

    missing = send_signed_request(live_server, credentials, "GET", "/demo-bucket/hello.txt")
    assert missing.status_code == 404
    assert b"NoSuchKey" in missing.content


def test_list_objects_v2_and_pagination(live_server, credentials):
    assert send_signed_request(live_server, credentials, "PUT", "/list-bucket").status_code == 200
    for key in ["alpha.txt", "bravo.txt", "nested/charlie.txt"]:
        assert send_signed_request(live_server, credentials, "PUT", f"/list-bucket/{key}", body=key.encode("utf-8")).status_code == 200

    response = send_signed_request(
        live_server,
        credentials,
        "GET",
        "/list-bucket",
        params={"list-type": "2", "max-keys": "2"},
    )
    assert response.status_code == 200
    root = ET.fromstring(response.content)
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    keys = [node.text for node in root.findall("./s3:Contents/s3:Key", ns)]
    assert keys == ["alpha.txt", "bravo.txt"]
    token = root.findtext("./s3:NextContinuationToken", namespaces=ns)
    assert token

    next_page = send_signed_request(
        live_server,
        credentials,
        "GET",
        "/list-bucket",
        params={"list-type": "2", "continuation-token": token},
    )
    assert next_page.status_code == 200
    next_root = ET.fromstring(next_page.content)
    next_keys = [node.text for node in next_root.findall("./s3:Contents/s3:Key", ns)]
    assert next_keys == ["nested/charlie.txt"]


def test_list_objects_v1_with_bucket_trailing_slash_and_encoding(live_server, credentials):
    assert send_signed_request(live_server, credentials, "PUT", "/v1-bucket").status_code == 200
    assert send_signed_request(live_server, credentials, "PUT", "/v1-bucket/plain.txt", body=b"1").status_code == 200
    assert send_signed_request(live_server, credentials, "PUT", "/v1-bucket/folder/a b.txt", body=b"2").status_code == 200

    response = send_signed_request(
        live_server,
        credentials,
        "GET",
        "/v1-bucket/",
        params={"prefix": "folder/", "max-keys": "250", "encoding-type": "url"},
    )
    assert response.status_code == 200
    root = ET.fromstring(response.content)
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    assert root.findtext("./s3:EncodingType", namespaces=ns) == "url"
    assert root.findtext("./s3:Prefix", namespaces=ns) == "folder/"
    keys = [node.text for node in root.findall("./s3:Contents/s3:Key", ns)]
    assert keys == ["folder/a%20b.txt"]


def test_single_range_get(live_server, credentials):
    assert send_signed_request(live_server, credentials, "PUT", "/range-bucket").status_code == 200
    payload = b"0123456789"
    assert send_signed_request(live_server, credentials, "PUT", "/range-bucket/blob.bin", body=payload).status_code == 200

    response = send_signed_request(
        live_server,
        credentials,
        "GET",
        "/range-bucket/blob.bin",
        headers={"range": "bytes=2-5"},
    )
    assert response.status_code == 206
    assert response.content == b"2345"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert response.headers["accept-ranges"] == "bytes"


def test_multipart_upload_happy_path(live_server, credentials):
    assert send_signed_request(live_server, credentials, "PUT", "/multipart-bucket").status_code == 200

    initiate = send_signed_request(
        live_server,
        credentials,
        "POST",
        "/multipart-bucket/big.bin",
        params=[("uploads", "")],
    )
    assert initiate.status_code == 200
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    root = ET.fromstring(initiate.content)
    upload_id = root.findtext("./s3:UploadId", namespaces=ns)
    assert upload_id

    part1 = send_signed_request(
        live_server,
        credentials,
        "PUT",
        "/multipart-bucket/big.bin",
        params={"uploadId": upload_id, "partNumber": "1"},
        body=b"hello ",
    )
    part2 = send_signed_request(
        live_server,
        credentials,
        "PUT",
        "/multipart-bucket/big.bin",
        params={"uploadId": upload_id, "partNumber": "2"},
        body=b"world",
    )
    assert part1.status_code == 200
    assert part2.status_code == 200

    complete_body = f"""
    <CompleteMultipartUpload>
      <Part><PartNumber>1</PartNumber><ETag>{part1.headers['ETag']}</ETag></Part>
      <Part><PartNumber>2</PartNumber><ETag>{part2.headers['ETag']}</ETag></Part>
    </CompleteMultipartUpload>
    """.strip().encode("utf-8")
    complete = send_signed_request(
        live_server,
        credentials,
        "POST",
        "/multipart-bucket/big.bin",
        params={"uploadId": upload_id},
        body=complete_body,
    )
    assert complete.status_code == 200
    assert b"-2" in complete.content

    get_object = send_signed_request(live_server, credentials, "GET", "/multipart-bucket/big.bin")
    assert get_object.status_code == 200
    assert get_object.content == b"hello world"
