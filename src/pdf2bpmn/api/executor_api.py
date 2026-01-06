"""
PDF2BPMN Executor API 엔드포인트
polling 방식 대신 직접 API로 호출할 수 있도록 제공

기존 executor.py의 execute 메서드를 그대로 활용하여 중복 없이 구현
"""

import json
import logging
import uuid
from typing import Optional, Dict, Any, List
from datetime import datetime

from fastapi import HTTPException, BackgroundTasks
from pydantic import BaseModel

from ..agent.executor import PDF2BPMNExecutor

logger = logging.getLogger(__name__)


# ========== Request/Response Models ==========

class ExecutorRequest(BaseModel):
    """Executor 실행 요청 모델"""
    # 필수 필드
    task_id: str
    proc_inst_id: Optional[str] = None
    tenant_id: Optional[str] = None
    
    # PDF 파일 경로 (로컬 경로 또는 Supabase Storage URL)
    pdf_paths: List[str] = []
    
    # 선택적 필드
    user_input: Optional[str] = None
    query: Optional[str] = None
    form_fields: Optional[Dict[str, Any]] = None
    form_id: Optional[str] = None


class ExecutorResponse(BaseModel):
    """Executor 실행 응답 모델"""
    job_id: str
    status: str
    message: str


class ExecutorStatus(BaseModel):
    """Executor 실행 상태 모델"""
    job_id: str
    status: str  # pending, processing, completed, failed, cancelled
    current_step: Optional[str] = None
    progress: int = 0
    message: Optional[str] = None
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    events: List[Dict[str, Any]] = []


# ========== Mock Classes for a2a SDK ==========

class MockRequestContext:
    """
    RequestContext를 모방하는 Mock 클래스
    
    executor.py의 _extract_context_data 메서드가 기대하는 구조를 정확히 구현
    """
    
    def __init__(self, request: ExecutorRequest):
        self.request = request
        
        # executor.py의 _extract_context_data가 기대하는 구조
        # - context.get_context_data() -> {"row": {...}, "extras": {...}}
        # - row: todo_record (id, proc_inst_id, root_proc_inst_id, tenant_id, user_input, query)
        # - extras: form_id, form_fields
        
        # user_input과 query에 pdf_paths가 없으면 자동으로 추가
        user_input = request.user_input
        if not user_input and request.pdf_paths:
            user_input = json.dumps({"pdf_paths": request.pdf_paths}, ensure_ascii=False)
        
        query = request.query
        if not query and request.pdf_paths:
            query = json.dumps({"pdf_paths": request.pdf_paths}, ensure_ascii=False)
        
        self._context_data = {
            "row": {
                "id": request.task_id,
                "proc_inst_id": request.proc_inst_id or request.task_id,
                "root_proc_inst_id": request.proc_inst_id or request.task_id,
                "tenant_id": request.tenant_id or "",
                "user_input": user_input or "",
                "query": query or "",
            },
            "extras": {
                "form_id": request.form_id,
                "form_fields": request.form_fields or {},
            }
        }
    
    def get_context_data(self) -> Dict[str, Any]:
        """컨텍스트 데이터 반환 (executor.py가 호출하는 메서드)"""
        return self._context_data


class MockEventQueue:
    """
    EventQueue를 모방하는 Mock 클래스
    
    executor.py의 _create_and_enqueue_event 메서드가 생성하는 이벤트를 처리
    - TaskStatusUpdateEvent: status 업데이트
    - TaskArtifactUpdateEvent: 최종 결과물
    """
    
    def __init__(self, job_id: str, status_store: Dict[str, ExecutorStatus]):
        self.job_id = job_id
        self.status_store = status_store
        self.events: List[Dict[str, Any]] = []
        
        # 초기 상태 설정
        if job_id not in status_store:
            status_store[job_id] = ExecutorStatus(
                job_id=job_id,
                status="pending",
                events=[]
            )
    
    def enqueue_event(self, event: Any):
        """
        이벤트를 큐에 추가하고 상태 업데이트
        
        executor.py에서 생성하는 이벤트 타입:
        1. TaskStatusUpdateEvent: status={state, message}, contextId, taskId, metadata, final
        2. TaskArtifactUpdateEvent: artifact, lastChunk, contextId, taskId
        """
        try:
            status = self.status_store.get(self.job_id)
            if not status:
                return
            
            # 이벤트 타입 확인
            event_type_name = type(event).__name__
            event_dict = {
                "type": event_type_name,
                "timestamp": datetime.now().isoformat(),
            }
            
            # TaskStatusUpdateEvent 처리
            if event_type_name == "TaskStatusUpdateEvent":
                # executor.py의 _create_and_enqueue_event 구조:
                # status = {"state": TaskState, "message": new_agent_text_message(...)}
                if hasattr(event, 'status') and isinstance(event.status, dict):
                    state = event.status.get('state')
                    message_obj = event.status.get('message')
                    
                    # message는 new_agent_text_message()로 생성된 객체
                    # content 속성에 JSON 문자열이 들어있음
                    payload = {}
                    if message_obj and hasattr(message_obj, 'content'):
                        try:
                            payload = json.loads(message_obj.content)
                        except (json.JSONDecodeError, AttributeError, KeyError):
                            pass
                    
                    event_dict["state"] = str(state) if state else None
                    event_dict["payload"] = payload
                    
                    # 상태 업데이트
                    if state:
                        state_str = str(state).lower() if hasattr(state, 'value') else str(state).lower()
                        
                        if 'submitted' in state_str:
                            status.status = "processing"
                            status.message = payload.get('message', '작업 시작됨')
                            status.progress = 0
                        elif 'working' in state_str:
                            status.status = "processing"
                            status.message = payload.get('message', '처리 중...')
                            status.current_step = payload.get('step', '')
                            # 진행률 추정 (단계별)
                            step_progress = self._estimate_progress(payload.get('step', ''))
                            if step_progress > 0:
                                status.progress = step_progress
                        elif 'completed' in state_str:
                            status.status = "completed"
                            status.progress = 100
                            status.message = payload.get('message', '완료')
                            if payload.get('result'):
                                status.result = payload.get('result')
                        elif 'failed' in state_str:
                            status.status = "failed"
                            status.error = payload.get('message', payload.get('error_message', '알 수 없는 오류'))
                            status.message = payload.get('message', '실패')
            
            # TaskArtifactUpdateEvent 처리 (최종 결과)
            elif event_type_name == "TaskArtifactUpdateEvent":
                if hasattr(event, 'artifact'):
                    artifact = event.artifact
                    if hasattr(artifact, 'text'):
                        try:
                            artifact_data = json.loads(artifact.text)
                            status.result = artifact_data
                            status.status = "completed"
                            status.progress = 100
                            status.message = "작업 완료"
                            
                            event_dict["artifact"] = artifact_data
                        except (json.JSONDecodeError, AttributeError, KeyError) as e:
                            logger.warning(f"Artifact 파싱 실패: {e}")
            
            # 이벤트 저장
            self.events.append(event_dict)
            status.events.append(event_dict)
            
            logger.debug(f"이벤트 처리됨 (job_id={self.job_id}, type={event_type_name})")
            
        except Exception as e:
            logger.error(f"이벤트 처리 중 오류: {e}", exc_info=True)
    
    def _estimate_progress(self, step: str) -> int:
        """단계 이름으로부터 진행률 추정"""
        step_progress_map = {
            "ingest_pdf": 10,
            "segment_sections": 20,
            "extract_candidates": 40,
            "normalize_entities": 50,
            "generate_skills": 70,
            "generate_dmn": 80,
            "assemble_bpmn": 90,
            "export_artifacts": 95,
        }
        
        for step_name, progress in step_progress_map.items():
            if step_name in step.lower():
                return progress
        
        return 0


# ========== Job Status Storage ==========

# 전역 상태 저장소 (실제로는 Redis나 DB를 사용하는 것이 좋음)
executor_jobs: Dict[str, ExecutorStatus] = {}

# 실행 중인 executor 인스턴스 저장 (취소 기능을 위해)
executor_instances: Dict[str, PDF2BPMNExecutor] = {}


# ========== API Functions ==========

async def execute_pdf2bpmn(
    request: ExecutorRequest,
    background_tasks: BackgroundTasks
) -> ExecutorResponse:
    """
    PDF2BPMN Executor 실행 (비동기)
    
    Args:
        request: 실행 요청
        background_tasks: FastAPI BackgroundTasks
        
    Returns:
        실행 응답 (job_id 포함)
    """
    # Job ID 생성
    job_id = str(uuid.uuid4())
    
    # PDF 경로 검증
    if not request.pdf_paths:
        raise HTTPException(
            status_code=400,
            detail="pdf_paths는 필수입니다. 최소 1개 이상의 PDF 파일 경로를 제공해주세요."
        )
    
    # 초기 상태 설정
    executor_jobs[job_id] = ExecutorStatus(
        job_id=job_id,
        status="pending",
        message="작업 대기 중..."
    )
    
    # 백그라운드 작업으로 실행
    background_tasks.add_task(
        _run_executor_background,
        job_id,
        request
    )
    
    return ExecutorResponse(
        job_id=job_id,
        status="pending",
        message="작업이 시작되었습니다."
    )


async def _run_executor_background(job_id: str, request: ExecutorRequest):
    """
    백그라운드에서 Executor 실행
    
    executor.py의 execute 메서드를 그대로 활용하여 전체 프로세스 실행
    
    Args:
        job_id: 작업 ID
        request: 실행 요청
    """
    executor = None
    try:
        # 상태 업데이트
        status = executor_jobs.get(job_id)
        if status:
            status.status = "processing"
            status.message = "Executor 초기화 중..."
        
        # Mock Context와 EventQueue 생성
        mock_context = MockRequestContext(request)
        mock_event_queue = MockEventQueue(job_id, executor_jobs)
        
        # Executor 생성 및 인스턴스 저장 (취소 기능을 위해)
        executor = PDF2BPMNExecutor()
        executor_instances[job_id] = executor
        
        logger.info(f"🚀 Executor 실행 시작 (job_id={job_id}, task_id={request.task_id})")
        logger.info(f"   - PDF 파일: {len(request.pdf_paths)}개")
        if request.pdf_paths:
            logger.info(f"   - 파일 경로: {request.pdf_paths[:3]}{'...' if len(request.pdf_paths) > 3 else ''}")
        
        # executor.execute() 호출 - 기존 코드 그대로 활용
        # 이 메서드는 전체 워크플로우를 실행합니다:
        # 1. PDF 파싱
        # 2. 섹션 분석 및 임베딩
        # 3. 엔티티 추출
        # 4. 정규화 및 중복 제거
        # 5. Agent Skill 문서 생성
        # 6. DMN 생성
        # 7. BPMN 생성
        # 8. 결과 저장 및 Supabase 업로드
        await executor.execute(mock_context, mock_event_queue)
        
        # 완료 상태 확인 (이벤트에서 이미 업데이트되었을 수 있음)
        status = executor_jobs.get(job_id)
        if status and status.status == "processing":
            status.status = "completed"
            status.progress = 100
            status.message = "작업이 완료되었습니다."
        
        logger.info(f"✅ Executor 실행 완료 (job_id={job_id})")
        
    except Exception as e:
        logger.error(f"❌ Executor 실행 중 오류 (job_id={job_id}): {e}", exc_info=True)
        
        # 오류 상태 업데이트
        status = executor_jobs.get(job_id)
        if status:
            status.status = "failed"
            status.error = str(e)
            status.message = f"오류 발생: {str(e)}"
    finally:
        # executor 인스턴스 제거
        if job_id in executor_instances:
            del executor_instances[job_id]


def get_executor_status(job_id: str) -> ExecutorStatus:
    """
    Executor 실행 상태 조회
    
    Args:
        job_id: 작업 ID
        
    Returns:
        실행 상태
    """
    if job_id not in executor_jobs:
        raise HTTPException(
            status_code=404,
            detail=f"작업을 찾을 수 없습니다: {job_id}"
        )
    
    return executor_jobs[job_id]


def cancel_executor_job(job_id: str) -> Dict[str, Any]:
    """
    Executor 작업 취소
    
    executor.py의 cancel() 메서드를 호출하여 작업 취소
    
    Args:
        job_id: 작업 ID
        
    Returns:
        취소 결과
    """
    if job_id not in executor_jobs:
        raise HTTPException(
            status_code=404,
            detail=f"작업을 찾을 수 없습니다: {job_id}"
        )
    
    status = executor_jobs[job_id]
    
    if status.status in ["completed", "failed", "cancelled"]:
        raise HTTPException(
            status_code=400,
            detail=f"이미 종료된 작업입니다: {status.status}"
        )
    
    # executor 인스턴스가 있으면 cancel() 호출
    if job_id in executor_instances:
        executor = executor_instances[job_id]
        try:
            # executor.py의 cancel() 메서드 호출 (async)
            # 백그라운드에서 실행 중인 경우를 위해 직접 _cancelled 플래그 설정
            # executor.cancel()은 단순히 self._cancelled = True를 설정하므로
            # 직접 설정하는 것이 더 안전함
            executor._cancelled = True
            logger.info(f"✅ Executor 취소 플래그 설정 완료 (job_id={job_id})")
        except Exception as e:
            logger.warning(f"⚠️ Executor 취소 중 오류: {e}")
    
    # 취소 상태로 변경
    status.status = "cancelled"
    status.message = "작업이 취소되었습니다."
    
    return {
        "job_id": job_id,
        "status": "cancelled",
        "message": "작업이 취소되었습니다."
    }


def list_executor_jobs(
    status_filter: Optional[str] = None,
    limit: int = 100
) -> List[ExecutorStatus]:
    """
    Executor 작업 목록 조회
    
    Args:
        status_filter: 상태 필터 (pending, processing, completed, failed, cancelled)
        limit: 최대 반환 개수
        
    Returns:
        작업 목록
    """
    jobs = list(executor_jobs.values())
    
    # 상태 필터 적용
    if status_filter:
        jobs = [j for j in jobs if j.status == status_filter]
    
    # 최신순 정렬 (job_id 기준)
    jobs.sort(key=lambda x: x.job_id, reverse=True)
    
    # 제한 적용
    return jobs[:limit]

