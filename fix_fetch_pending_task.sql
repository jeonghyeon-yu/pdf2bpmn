-- fetch_pending_task 함수 수정: status = 'NEW'도 포함하도록 수정
-- 두 개의 함수 오버로드 모두 수정

-- 함수 1: p_env 파라미터 없는 버전
CREATE OR REPLACE FUNCTION public.fetch_pending_task(
    p_agent_orch text, 
    p_consumer text, 
    p_limit integer
)
RETURNS TABLE(
    id uuid, 
    user_id text, 
    proc_inst_id text, 
    proc_def_id text, 
    activity_id text, 
    activity_name text, 
    start_date timestamp without time zone, 
    end_date timestamp without time zone, 
    description text, 
    tool text, 
    due_date timestamp without time zone, 
    tenant_id text, 
    reference_ids text[], 
    adhoc boolean, 
    assignees jsonb, 
    duration integer, 
    output jsonb, 
    retry integer, 
    consumer text, 
    log text, 
    draft jsonb, 
    project_id uuid, 
    feedback jsonb, 
    updated_at timestamp with time zone, 
    username text, 
    status todo_status, 
    agent_mode agent_mode, 
    agent_orch text, 
    temp_feedback text, 
    draft_status draft_status, 
    task_type draft_status, 
    query text
)
LANGUAGE plpgsql
AS $function$
BEGIN
  RETURN QUERY
    WITH cte AS (
      SELECT
        t.*,
        t.draft_status AS task_type
      FROM todolist AS t
      WHERE t.status IN ('NEW', 'IN_PROGRESS')  -- ✅ NEW 상태도 포함
        AND (p_agent_orch IS NULL OR p_agent_orch = '' OR t.agent_orch::text = p_agent_orch)
        AND (
          (t.agent_mode IN ('DRAFT','COMPLETE') AND t.draft IS NULL AND t.draft_status IS NULL)
          OR t.draft_status = 'FB_REQUESTED'
        )
      ORDER BY t.start_date
      LIMIT p_limit
      FOR UPDATE SKIP LOCKED
    ),
    upd AS (
      UPDATE todolist AS t
         SET draft_status = 'STARTED',
             consumer     = p_consumer,
             status       = CASE WHEN t.status = 'NEW' THEN 'IN_PROGRESS'::todo_status ELSE t.status END  -- ✅ NEW를 IN_PROGRESS로 변경
        FROM cte
       WHERE t.id = cte.id
       RETURNING
         t.id,
         t.user_id,
         t.proc_inst_id,
         t.proc_def_id,
         t.activity_id,
         t.activity_name,
         t.start_date,
         t.end_date,
         t.description,
         t.tool,
         t.due_date,
         t.tenant_id,
         t.reference_ids,
         t.adhoc,
         t.assignees,
         t.duration,
         t.output,
         t.retry,
         t.consumer,
         t.log,
         t.draft,
         t.project_id,
         t.feedback,
         t.updated_at,
         t.username,
         t.status,
         t.agent_mode,
         t.agent_orch,
         t.temp_feedback,
         t.draft_status,
         cte.task_type,
         t.query
    )
    SELECT * FROM upd;
END;
$function$;

-- 함수 2: p_env 파라미터 있는 버전
CREATE OR REPLACE FUNCTION public.fetch_pending_task(
    p_agent_orch text, 
    p_consumer text, 
    p_env text DEFAULT NULL::text, 
    p_limit integer DEFAULT 10
)
RETURNS TABLE(
    id uuid, 
    user_id text, 
    proc_inst_id text, 
    proc_def_id text, 
    activity_id text, 
    activity_name text, 
    start_date timestamp without time zone, 
    end_date timestamp without time zone, 
    description text, 
    tool text, 
    due_date timestamp without time zone, 
    tenant_id text, 
    reference_ids text[], 
    adhoc boolean, 
    assignees jsonb, 
    duration integer, 
    output jsonb, 
    retry integer, 
    consumer text, 
    log text, 
    draft jsonb, 
    project_id uuid, 
    feedback jsonb, 
    updated_at timestamp with time zone, 
    username text, 
    status todo_status, 
    agent_mode agent_mode, 
    agent_orch text, 
    temp_feedback text, 
    draft_status draft_status, 
    task_type draft_status, 
    query text
)
LANGUAGE plpgsql
AS $function$
BEGIN
  RETURN QUERY
    WITH cte AS (
      SELECT t.*, t.draft_status AS task_type
      FROM todolist AS t
      WHERE t.status IN ('NEW', 'IN_PROGRESS')  -- ✅ NEW 상태도 포함
        AND (p_agent_orch IS NULL OR p_agent_orch = '' OR t.agent_orch::text = p_agent_orch)
        AND (
          (t.agent_mode IN ('DRAFT','COMPLETE') AND t.draft IS NULL AND t.draft_status IS NULL)
          OR t.draft_status = 'FB_REQUESTED'
        )
      ORDER BY t.start_date
      LIMIT p_limit
      FOR UPDATE SKIP LOCKED
    ),
    upd AS (
      UPDATE todolist AS t
         SET draft_status = 'STARTED',
             consumer     = p_consumer,
             status       = CASE WHEN t.status = 'NEW' THEN 'IN_PROGRESS'::todo_status ELSE t.status END  -- ✅ NEW를 IN_PROGRESS로 변경
        FROM cte
       WHERE t.id = cte.id
       RETURNING
         t.id, t.user_id, t.proc_inst_id, t.proc_def_id, t.activity_id, t.activity_name,
         t.start_date, t.end_date, t.description, t.tool, t.due_date, t.tenant_id,
         t.reference_ids, t.adhoc, t.assignees, t.duration, t.output, t.retry, t.consumer,
         t.log, t.draft, t.project_id, t.feedback, t.updated_at, t.username, t.status,
         t.agent_mode, t.agent_orch::text,
         t.temp_feedback, t.draft_status, cte.task_type,
         t.query
    )
    SELECT * FROM upd;
END;
$function$;


