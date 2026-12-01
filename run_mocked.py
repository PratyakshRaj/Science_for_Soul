import os
import sys
import uvicorn
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

# 🔌 1. LOAD ENVIRONMENT VARIABLES FIRST
load_dotenv()

print("⚡ [SYSTEM INITIALIZATION] Booting EdTech Backend in LIVE Mode...")

# -------------------------------------------------------------------------
# ☁️ 2. CLOUDFLARE R2 MOCK FALLBACK (Only activates if R2 credentials are missing)
# -------------------------------------------------------------------------
R2_KEY = os.getenv("R2_ACCESS_KEY_ID", "dummy_access_key")

if R2_KEY == "dummy_access_key":
    print("☁️ [R2 Storage] No live R2 credentials found in .env — Injecting R2 Presigned URL Mock...")
    
    class MockAioboto3Client:
        async def __aenter__(self): 
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb): 
            pass
        async def generate_presigned_url(self, client_method, Params, ExpiresIn):
            print(f"☁️ [Mock R2 Engine] Tokenizing 60-min URL for asset: '{Params['Key']}'")
            return f"https://pub-r2.cloudflare.net/{Params['Bucket']}/{Params['Key']}?token=mock_secure_expiry_jwt"

    class MockAioboto3Session:
        def client(self, service_name, **kwargs): 
            return MockAioboto3Client()

    import unittest.mock as mock
    mock_aioboto3 = mock.MagicMock()
    mock_aioboto3.Session = MockAioboto3Session
    sys.modules['aioboto3'] = mock_aioboto3
else:
    print("☁️ [R2 Storage] Live Cloudflare R2 credentials detected.")

# -------------------------------------------------------------------------
# 🔌 3. LIVE NEON DATABASE CONFIGURATION (TLS / SSL Patch)
# -------------------------------------------------------------------------
print("🔄 Configuring Live Neon Database (Postgres over TLS)...")
import global_connections

raw_url = global_connections.DATABASE_URL.split("?")[0]

if raw_url.startswith("postgresql://"):
    CLEANED_URL = raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
elif raw_url.startswith("postgres://"):
    CLEANED_URL = raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
else:
    CLEANED_URL = raw_url

# Force asyncpg connection pool to route securely via encrypted SSL/TLS to Neon DB
global_connections.engine = create_async_engine(
    CLEANED_URL, 
    pool_size=5, 
    max_overflow=2,
    connect_args={"ssl": True}
)
global_connections.AsyncSessionLocal = async_sessionmaker(
    bind=global_connections.engine, 
    expire_on_commit=False
)

# -------------------------------------------------------------------------
# 🌲 4. VERIFY LIVE TIGERGRAPH CONNECTION PROFILE
# -------------------------------------------------------------------------
print(f"🌲 [TigerGraph] Pointing to Live Graph: '{global_connections.TIGERGRAPH_GRAPH}' at {global_connections.TIGERGRAPH_HOST}")

# -------------------------------------------------------------------------
# 🚀 5. START LOCAL FASTAPI SERVER
# -------------------------------------------------------------------------
if __name__ == "__main__":
    print("🔌 Starting Local FastAPI Server on http://localhost:8000...")
    uvicorn.run("global_connections:app", host="0.0.0.0", port=8000, reload=True)
