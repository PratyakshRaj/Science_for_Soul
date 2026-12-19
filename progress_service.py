import asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime, timezone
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

# ----------------------------------------------------
# 🚀 ASYNC SERVICE CONTROLLERS FOR FASTAPI
# ----------------------------------------------------
async def process_topic_completion(user_id: int, topic_id: str, db: AsyncSession) -> dict:
    """Logs topic completion in Postgres and creates COMPLETED_TOPIC edge in TigerGraph."""
    query = text("""
        INSERT INTO student_topic_progress (user_id, topic_id, completed, updated_at)
        VALUES (:user_id, :topic_id, TRUE, NOW())
        ON CONFLICT (user_id, topic_id) DO UPDATE SET completed = TRUE, updated_at = NOW();
    """)
    await db.execute(query, {"user_id": user_id, "topic_id": topic_id})
    await db.commit()

    graph_success = await asyncio.to_thread(_sync_mark_topic_complete, user_id, topic_id)
    return {"status": "success", "graph_synced": graph_success}

async def process_quiz_submission(user_id: int, quiz_id: str, answers: list, db: AsyncSession) -> dict:
    """
    Logs quiz performance strictly in Postgres 'quiz_attempts'. 
    No ATTEMPTED_QUIZ edge is created in TigerGraph.
    """
    total_questions = len(answers)
    correct_count = sum(1 for ans in answers if ans.get("is_correct") is True)
    score = (correct_count / total_questions) * 100 if total_questions > 0 else 0.0
    passed = score >= 70.0

    query = text("""
        INSERT INTO quiz_attempts (user_id, quiz_id, score, passed, created_at)
        VALUES (:user_id, :quiz_id, :score, :passed, NOW())
        ON CONFLICT (user_id, quiz_id) DO NOTHING;
    """)
    await db.execute(query, {"user_id": user_id, "quiz_id": quiz_id, "score": score, "passed": passed})
    await db.commit()

    return {
        "status": "success",
        "score": score,
        "passed": passed
    }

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
    Permanently records first attempt of a practice question in Postgres.
    ON CONFLICT (user_id, question_id) DO NOTHING ensures retakes do not overwrite the initial attempt.
    """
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

    return {
        "status": "success",
        "question_id": question_id,
        "first_attempt_saved": first_time,
        "is_correct": is_correct
    }

async def get_saved_topic_questions(user_id: int, topic_id: str, db: AsyncSession) -> list:
    """Fetches all answered questions for a topic to reload UI state."""
    query = text("""
        SELECT question_id, topic_name, part_number, selected_option, is_correct, answered_at
        FROM student_question_answers
        WHERE user_id = :user_id AND topic_id = :topic_id;
    """)
    result = await db.execute(query, {"user_id": user_id, "topic_id": topic_id})
    return [dict(row) for row in result.mappings().all()]