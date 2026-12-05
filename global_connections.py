import os
import asyncio
import requests
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import text
import pyTigerGraph as tg
from dotenv import load_dotenv
from pydantic import BaseModel
from datetime import datetime, timezone
from storage_service import generate_secure_expiry_url
from progress_service import process_topic_completion, process_quiz_submission

# 🔌 Load local configuration parameters from .env
load_dotenv()

# 🛠️ ENV CONFIGURATION & CONNECTIONS
raw_db_url = os.getenv("DATABASE_URL")

if not raw_db_url:
    raise ValueError("❌ CRITICAL: DATABASE_URL is missing from environment or .env file.")

# 🔧 AUTO-FIX PREFIX: Ensure SQLAlchemy uses the async driver even if env drops it
if raw_db_url.startswith("postgresql://"):
    DATABASE_URL = raw_db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
elif raw_db_url.startswith("postgres://"):
    DATABASE_URL = raw_db_url.replace("postgres://", "postgresql+asyncpg://", 1)
else:
    DATABASE_URL = raw_db_url

TIGERGRAPH_HOST = os.getenv("TIGERGRAPH_HOST")
TIGERGRAPH_SECRET = os.getenv("TIGERGRAPH_SECRET")
TIGERGRAPH_TOKEN = os.getenv("TIGERGRAPH_TOKEN")
TIGERGRAPH_USER = os.getenv("TIGERGRAPH_USER", "tigergraph")
TIGERGRAPH_PASSWORD = os.getenv("TIGERGRAPH_PASSWORD")
TIGERGRAPH_GRAPH = os.getenv("TIGERGRAPH_GRAPH", "CurriculumGraph")

# 1. Relational Database Connection Engine Pool (Neon Postgres)
engine = create_async_engine(DATABASE_URL, pool_size=5, max_overflow=2)
AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)

# 2. Global Graph Interface Initialization
graph_conn = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Handles thread-safe ecosystem initialization on startup."""
    global graph_conn
    
    # 1. Initialize connection with user credentials
    conn_kwargs = {
        "host": TIGERGRAPH_HOST,
        "graphname": TIGERGRAPH_GRAPH,
    }
    
    if TIGERGRAPH_USER and TIGERGRAPH_PASSWORD:
        conn_kwargs["username"] = TIGERGRAPH_USER
        conn_kwargs["password"] = TIGERGRAPH_PASSWORD

    graph_conn = tg.TigerGraphConnection(**conn_kwargs)

    # 2. Exchange Secret for a valid RESTPP Session Token
    try:
        if TIGERGRAPH_SECRET:
            token_res = graph_conn.getToken(TIGERGRAPH_SECRET)
            # Handle string or tuple return types from pyTigerGraph
            token_val = token_res if isinstance(token_res, (list, tuple)) else token_res
            graph_conn.apiToken = token_val
            print("✅ TigerGraph RESTPP Session Token successfully acquired.")
        elif TIGERGRAPH_USER and TIGERGRAPH_PASSWORD:
            secret = graph_conn.createSecret()
            token_res = graph_conn.getToken(secret)
            token_val = token_res if isinstance(token_res, (list, tuple)) else token_res
            graph_conn.apiToken = token_val
            print("✅ TigerGraph RESTPP Session Token generated via credentials.")
    except Exception as err:
        print(f"⚠️ TigerGraph Token Auth Warning: {err}")

    # 3. Mount HTTP Adapter onto pyTigerGraph's internal session
    adapter = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20)
    http_session = getattr(graph_conn, "_session", getattr(graph_conn, "session", None))
    if http_session:
        http_session.mount("https://", adapter)
        http_session.mount("http://", adapter)
    
    yield
    await engine.dispose()

app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],  # Adjust for your frontend environment
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session

# ----------------------------------------------------
# 🔄 THREAD-SAFE LAZY INITIALIZATION PATTERN
# ----------------------------------------------------
def _sync_ensure_graph_node(student_id: int, email: str) -> str:
    """Internal blocking worker method intended to execute safely inside worker thread."""
    student_vertex_id = f"student_{student_id}"
    try:
        vertices = graph_conn.getVerticesById("Student", student_vertex_id)
        if not vertices:
            raise Exception("Vertex missing")
    except Exception:
        print(f"⚠️ Lazy Init: Synchronizing missing student node {student_vertex_id}...")
        
        # ✅ Generate an ISO/formatted UTC timestamp string for TigerGraph RESTPP
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        
        graph_conn.upsertVertex(
            vertexType="Student",
            vertexId=student_vertex_id,
            attributes={"email": email, "created_at": now_str}
        )
    return student_vertex_id

# ----------------------------------------------------
# 🚀 1. STUDENT DASHBOARD & SYLLABUS PROGRESS
# ----------------------------------------------------
@app.get("/api/dashboard/{user_id}")
async def load_student_dashboard(user_id: int, user_password: str, db: AsyncSession = Depends(get_db)):
    # 1. Verification Logic Pipeline (Postgres)
    query = text("SELECT id, password, email, is_active, has_active_subscription FROM users WHERE id = :id AND password = :password")
    result = await db.execute(query, {"id": user_id, "password": user_password})
    user = result.mappings().first()

    if not user or not user["is_active"]:
        raise HTTPException(status_code=404, detail="User account not found.")

    if not user["has_active_subscription"]:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="💳 Active subscription required."
        )

    # 2. Lazy Node Sync (Offloaded to background thread)
    graph_node_id = await asyncio.to_thread(
        _sync_ensure_graph_node, user["id"], user["email"]
    )

    # 3. Query Graph for Full Syllabus and Progress
    try:
        syllabus_data = await asyncio.to_thread(
            graph_conn.runInstalledQuery, "GetSyllabusAndProgress", {"student_id": graph_node_id}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Graph runtime error: {str(e)}")

    return {
        "status": "success",
        "student_graph_id": graph_node_id,
        "syllabus": syllabus_data
    }

# ----------------------------------------------------
# 💡 2. TOPIC ACCESS & PREREQUISITE CHECK (PRESIGNED URLS)
# ----------------------------------------------------
@app.get("/api/topics/{topic_id}/access/{user_id}")
async def get_topic_details_and_media(topic_id: str, user_id: int):
    student_node_id = f"student_{user_id}"

    # 1. Check missing prerequisites via TigerGraph GSQL query
    try:
        prereq_result = await asyncio.to_thread(
            graph_conn.runInstalledQuery, "CheckTopicPrerequisites",
            {"target_topic_id": topic_id, "student_id": student_node_id}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Prerequisite check error: {str(e)}")

    # 2. Fetch Topic vertex attributes (video_path & pdf_path)
    try:
        topic_vertices = await asyncio.to_thread(graph_conn.getVerticesById, "Topic", topic_id)
        if not topic_vertices:
            raise HTTPException(status_code=404, detail=f"Topic '{topic_id}' not found.")
        
        # ✅ FIX: Added [0] to extract the dict from the list
        vertex_data = topic_vertices[0] if isinstance(topic_vertices, list) and len(topic_vertices) > 0 else topic_vertices
        topic_attrs = vertex_data.get("attributes", {}) if isinstance(vertex_data, dict) else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching topic vertex: {str(e)}")

    # 3. Fetch connected Quiz ID for this Topic via HAS_QUIZ edge
    quiz_id = None
    try:
        quiz_edges = await asyncio.to_thread(
            graph_conn.getEdges, "Topic", topic_id, "HAS_QUIZ"
        )
        if quiz_edges:
            if isinstance(quiz_edges, list) and len(quiz_edges) > 0:
                quiz_id = quiz_edges[0].get("to_id") if isinstance(quiz_edges[0], dict) else None
            elif isinstance(quiz_edges, dict):
                quiz_id = quiz_edges.get("to_id")
    except Exception as e:
        print(f"⚠️ Quiz lookup warning: {e}")

    video_key = topic_attrs.get("video_path")
    pdf_key = topic_attrs.get("pdf_path")

    # 4. Generate presigned Cloudflare R2 links (60-minute expiry)
    signed_video_url = await generate_secure_expiry_url(video_key) if video_key else None
    signed_pdf_url = await generate_secure_expiry_url(pdf_key) if pdf_key else None

    return {
        "topic_id": topic_id,
        "title": topic_attrs.get("title"),
        "quiz_id": quiz_id,
        "signed_video_url": signed_video_url,
        "signed_pdf_url": signed_pdf_url,
        "prerequisite_status": prereq_result
    }
# ----------------------------------------------------
# 🔍 3. QUESTION REMEDIATION LOOKUP
# ----------------------------------------------------
@app.get("/api/questions/{question_id}/remediation")
async def get_question_remediation_links(question_id: str):
    try:
        remediation_data = await asyncio.to_thread(
            graph_conn.runInstalledQuery, "GetQuestionRemediation", {"question_id": question_id}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Remediation lookup error: {str(e)}")

    return {
        "question_id": question_id,
        "remediation": remediation_data
    }

# ----------------------------------------------------
# ❓ 4. GET QUIZ QUESTIONS
# ----------------------------------------------------
@app.get("/api/quizzes/{quiz_id}/questions")
async def get_quiz_questions(quiz_id: str):
    try:
        questions_data = await asyncio.to_thread(
            graph_conn.runInstalledQuery, "GetQuizQuestions", {"quiz_id": quiz_id}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Quiz query error: {str(e)}")

    return {
        "quiz_id": quiz_id,
        "questions": questions_data
    }

# ----------------------------------------------------
# 📥 PYDANTIC SCHEMAS & COMPLETION ENDPOINTS
# ----------------------------------------------------
class TopicCompletePayload(BaseModel):
    topic_id: str

class QuizAnswer(BaseModel):
    question_id: str
    chosen_option_id: int
    is_correct: bool

class QuizSubmissionPayload(BaseModel):
    quiz_id: str
    answers: list[QuizAnswer]

@app.post("/api/topics/complete/{user_id}")
async def complete_topic(user_id: int, payload: TopicCompletePayload, db: AsyncSession = Depends(get_db)):
    return await process_topic_completion(user_id, payload.topic_id, db)

@app.post("/api/quizzes/submit/{user_id}")
async def submit_quiz(user_id: int, payload: QuizSubmissionPayload, db: AsyncSession = Depends(get_db)):
    raw_answers = [answer.model_dump() for answer in payload.answers]
    return await process_quiz_submission(user_id, payload.quiz_id, raw_answers, db)
