import os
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

async def generate_secure_expiry_url(asset_path: str) -> str:
    """Generates a tokenized Cloudflare R2 presigned URL expiring in 60 minutes."""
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
            Params={
                'Bucket': R2_BUCKET_NAME,
                'Key': asset_path
            },
            ExpiresIn=3600
        )
        return presigned_url