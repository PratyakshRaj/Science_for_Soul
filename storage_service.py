import os
import time
import aioboto3
from botocore.config import Config
from dotenv import load_dotenv

load_dotenv()

R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID", "dummy-account-id")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "dummy-access-key")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "dummy-secret-key")
R2_BUCKET_NAME = os.getenv("R2_BUCKET_NAME", "student-assets")
R2_ENDPOINT_URL = f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
s3_config = Config(s3={'addressing_style': 'path'})

# Existing read function (60-minute GET expiry)
async def generate_secure_expiry_url(asset_path: str) -> str:
    """Generates a tokenized Cloudflare R2 presigned GET URL expiring in 60 minutes."""
    session = aioboto3.Session()
    async with session.client(
        's3',
        endpoint_url=R2_ENDPOINT_URL,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=s3_config
    ) as s3_client:
        
        presigned_url = await s3_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': R2_BUCKET_NAME, 'Key': asset_path},
            ExpiresIn=1200
        )
        return presigned_url

# 🚀 NEW: Write function for Teacher Uploads (15-minute PUT expiry)
async def generate_presigned_upload_url(category: str, file_name: str, file_type: str) -> dict:
    """
    Generates a 15-minute presigned PUT URL for direct browser uploads to R2.
    Categories: 'topic_doc', 'solution_doc', 'quiz_doc', 'topic_video'
    """
    timestamp = int(time.time())
    clean_filename = file_name.replace(" ", "_")
    
    # Organize into clean R2 folder structure
    folder_mapping = {
        "topic_doc": "docs",
        "solution_doc": "solutions",
        "quiz_doc": "quizzes",
        "topic_video": "videos"
    }
    folder = folder_mapping.get(category, "uploads")
    r2_storage_key = f"{folder}/{timestamp}_{clean_filename}"

    session = aioboto3.Session()
    async with session.client(
        's3',
        endpoint_url=R2_ENDPOINT_URL,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=s3_config
    ) as s3_client:
        
        upload_url = await s3_client.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': R2_BUCKET_NAME,
                'Key': r2_storage_key,
                'ContentType': file_type
            },
            ExpiresIn=900  # 15 minutes
        )

        return {
            "upload_url": upload_url,
            "r2_storage_key": r2_storage_key
        }