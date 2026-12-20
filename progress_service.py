import asyncio
from datetime import datetime, timezone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
import global_connections

# ----------------------------------------------------
# 🔄 THREAD-SAFE GRAPH PROGRESS UPDATERS
# ----------------------------------------------------
def _sync_mark_topic_complete(student_id: int, topic_id: str) -> bool:
    """Tells TigerGraph to create a 'COMPLETED_TOPIC' edge between student and topic."""
    student_vertex_id = f"student_{student_id}"
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        global_connections.graph_conn.upsertEdge(
            sourceVertexType="Student",
            sourceVertexId=student_vertex_id,
            edgeType="COMPLETED_TOPIC",
            targetVertexType="Topic",
            targetVertexId=topic_id,
            attributes={"completed_at": now_str}
        )
        return True
    except Exception as e:
        print(f"⚠️ Graph Progress Sync Error (Topic): {str(e)}")
        return False

def _sync_record_quiz_performance(student_id: int, quiz_id: str, score: float, passed: bool) -> bool:
    """Tells TigerGraph about quiz performance to flag knowledge gaps dynamically."""
    student_vertex_id = f"student_{student_id}"
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        global_connections.graph_conn.upsertEdge(
            sourceVertexType="Student",
            sourceVertexId=student_vertex_id,
            edgeType="ATTEMPTED_QUIZ",
            targetVertexType="Quiz",
            targetVertexId=quiz_id,
            attributes={"score": score, "passed": passed, "attempted_at": now_str}
        )
        return True
    except Exception as e:
        print(f"⚠️ Graph Progress Sync Error (Quiz): {str(e)}")
        return False

# ----------------------------------------------------
# 🚀 ASYNC SERVICE CONTROLLERS FOR FASTAPI
# ----------------------------------------------------
async def process_topic_completion(user_id: int, topic_id: str, db: AsyncSession = None) -> dict:
    """Creates the COMPLETED_TOPIC edge in TigerGraph (Postgres table write removed)."""
    # Non-blocking graph update offloaded to thread pool
    graph_success = await asyncio.to_thread(_sync_mark_topic_complete, user_id, topic_id)
    
    return {"status": "success", "graph_synced": graph_success}

async def process_quiz_submission(user_id: int, quiz_id: str, answers: list, db: AsyncSession) -> dict:
    total_questions = len(answers)
    correct_count = sum(1 for ans in answers if ans.get("is_correct") is True)
    score = (correct_count / total_questions) * 100 if total_questions > 0 else 0.0
    passed = score >= 70.0

    # Write permanent log to Postgres
    query = text("""
        INSERT INTO quiz_attempts (user_id, quiz_id, score, passed, created_at)
        VALUES (:user_id, :quiz_id, :score, :passed, NOW())
        ON CONFLICT (user_id, quiz_id) DO NOTHING;
    """)
    await db.execute(query, {"user_id": user_id, "quiz_id": quiz_id, "score": score, "passed": passed})
    await db.commit()

    # Offload telemetry data to TigerGraph
    graph_success = await asyncio.to_thread(_sync_record_quiz_performance, user_id, quiz_id, score, passed)

    return {
        "status": "success",
        "score": score,
        "passed": passed,
        "graph_synced": graph_success
    }

# ----------------------------------------------------
# PERMANENT QUESTION SUBMISSION WITH AUTO TIGERGRAPH EDGE
# ----------------------------------------------------
async def record_question_submission(
    user_id: int,
    topic_id: str,
    topic_name: str,
    part_number: int,
    question_id: str,
    selected_option: str,
    is_correct: bool,
    db: AsyncSession
) -> dict:
    """
    1. Permanently records question attempt in Postgres (student_question_answers).
    2. Checks if all practice questions for this topic are completed.
    3. Automatically creates COMPLETED_TOPIC edge in TigerGraph when finished.
    """
    # Step 1: Record attempt in Postgres
    query = text("""
        INSERT INTO student_question_answers 
            (user_id, topic_id, topic_name, part_number, question_id, selected_option, is_correct, answered_at)
        VALUES 
            (:user_id, :topic_id, :topic_name, :part_number, :question_id, :selected_option, :is_correct, NOW())
        ON CONFLICT (user_id, question_id) DO NOTHING;
    """)
    
    result = await db.execute(query, {
        "user_id": user_id,
        "topic_id": topic_id,
        "topic_name": topic_name,
        "part_number": part_number,
        "question_id": question_id,
        "selected_option": selected_option,
        "is_correct": is_correct
    })
    await db.commit()

    first_time = result.rowcount > 0

    # Step 2: Check total unique questions answered by student for this topic in Postgres
    count_query = text("""
        SELECT COUNT(DISTINCT question_id) AS answered_count
        FROM student_question_answers
        WHERE user_id = :user_id AND topic_id = :topic_id;
    """)
    count_res = await db.execute(count_query, {"user_id": user_id, "topic_id": topic_id})
    answered_count = count_res.scalar() or 0

    # Step 3: Fetch total required practice questions from TigerGraph
    total_topic_questions = 0
    try:
        topic_questions = await asyncio.to_thread(
            global_connections.graph_conn.runInstalledQuery,
            "GetTopicQuestions",
            {"topic_id": topic_id}
        )
        if topic_questions and len(topic_questions) > 0:
            raw_data = topic_questions[0] if isinstance(topic_questions, list) else topic_questions
            questions_list = raw_data.get("Questions", [])
            total_topic_questions = len(questions_list)
    except Exception as e:
        print(f"⚠️ Warning checking topic question count: {e}")

    # Step 4: Auto-create COMPLETED_TOPIC edge in TigerGraph if all questions are finished!
    topic_completed = False
    if total_topic_questions > 0 and answered_count >= total_topic_questions:
        await process_topic_completion(user_id, topic_id, db)
        topic_completed = True

    return {
        "status": "success",
        "question_id": question_id,
        "first_attempt_saved": first_time,
        "is_correct": is_correct,
        "answered_count": answered_count,
        "total_topic_questions": total_topic_questions,
        "topic_completed": topic_completed
    }

# ----------------------------------------------------
# FETCH SAVED TOPIC/PART QUESTIONS ON RELOAD
# ----------------------------------------------------
async def get_saved_topic_questions(
    user_id: int,
    topic_id: str,
    db: AsyncSession
) -> list:
    """Fetches all answered questions for reloading UI state."""
    query = text("""
        SELECT question_id, topic_name, part_number, selected_option, is_correct, answered_at
        FROM student_question_answers
        WHERE user_id = :user_id AND topic_id = :topic_id;
    """)
    result = await db.execute(query, {"user_id": user_id, "topic_id": topic_id})
    return [dict(row) for row in result.mappings().all()]