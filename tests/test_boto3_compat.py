from __future__ import annotations


def test_boto3_subset_compatibility(boto3_client):
    bucket = "boto3-bucket"
    boto3_client.create_bucket(Bucket=bucket)

    put = boto3_client.put_object(Bucket=bucket, Key="folder/data.txt", Body=b"abcdef", ContentType="text/plain")
    assert "ETag" in put

    head = boto3_client.head_object(Bucket=bucket, Key="folder/data.txt")
    assert head["ContentLength"] == 6
    assert head["ContentType"] == "text/plain"

    get = boto3_client.get_object(Bucket=bucket, Key="folder/data.txt", Range="bytes=1-3")
    assert get["Body"].read() == b"bcd"

    listing = boto3_client.list_objects_v2(Bucket=bucket)
    assert listing["KeyCount"] == 1
    assert listing["Contents"][0]["Key"] == "folder/data.txt"

    mp = boto3_client.create_multipart_upload(Bucket=bucket, Key="multipart.bin", ContentType="application/octet-stream")
    upload_id = mp["UploadId"]
    part1 = boto3_client.upload_part(Bucket=bucket, Key="multipart.bin", UploadId=upload_id, PartNumber=1, Body=b"123")
    part2 = boto3_client.upload_part(Bucket=bucket, Key="multipart.bin", UploadId=upload_id, PartNumber=2, Body=b"456")
    boto3_client.complete_multipart_upload(
        Bucket=bucket,
        Key="multipart.bin",
        UploadId=upload_id,
        MultipartUpload={
            "Parts": [
                {"PartNumber": 1, "ETag": part1["ETag"]},
                {"PartNumber": 2, "ETag": part2["ETag"]},
            ]
        },
    )
    final = boto3_client.get_object(Bucket=bucket, Key="multipart.bin")
    assert final["Body"].read() == b"123456"
