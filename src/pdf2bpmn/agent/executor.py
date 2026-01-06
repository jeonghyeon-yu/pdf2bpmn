"""
PDF2BPMN Executor - ProcessGPT Agent SDK용
비동기 처리 기반 PDF to BPMN 변환 Executor
"""

import json
import logging
import uuid
import asyncio
import concurrent.futures
import os
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Optional, Dict, Any, List
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen, Request

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import TaskStatusUpdateEvent, TaskArtifactUpdateEvent, TaskState
from a2a.utils import new_agent_text_message, new_text_artifact

from ..workflow.graph import PDF2BPMNWorkflow
from ..config import Config
from ..converters.bpmn_to_json import BPMNToJSONConverter

logger = logging.getLogger(__name__)

# Supabase 클라이언트는 선택적으로 import
try:
    from supabase import create_client
    SUPABASE_AVAILABLE = True
except ImportError:
    SUPABASE_AVAILABLE = False
    logger.warning("supabase 패키지가 설치되지 않았습니다. Storage 업로드 기능을 사용할 수 없습니다.")


class CancelledError(Exception):
    """작업 취소 예외"""
    pass


class PDF2BPMNExecutor(AgentExecutor):
    """
    PDF to BPMN conversion executor using ProcessGPT SDK.
    비동기 처리를 통해 기존 PDF2BPMNWorkflow를 실행합니다.
    """
    
    def __init__(self):
        """Executor 초기화"""
        self._cancelled = False
        self.workflow = PDF2BPMNWorkflow()
        # 비동기 처리를 위한 ThreadPoolExecutor
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        # Supabase 클라이언트 초기화 (선택적)
        # SERVICE_ROLE_KEY 우선, 없으면 SUPABASE_ANON_KEY 사용
        self._supabase_client: Optional[Any] = None
        supabase_key = Config.get_supabase_key()
        
        if SUPABASE_AVAILABLE and Config.SUPABASE_URL and supabase_key:
            try:
                self._supabase_client = create_client(
                    Config.SUPABASE_URL,
                    supabase_key
                )
                key_type = "SERVICE_ROLE_KEY" if Config.SUPABASE_SERVICE_ROLE_KEY else "ANON_KEY"
                logger.info(f"✅ Supabase 클라이언트 초기화 완료 (URL: {Config.SUPABASE_URL}, Bucket: {Config.SUPABASE_STORAGE_BUCKET}, Key: {key_type})")
            except Exception as e:
                logger.warning(f"⚠️ Supabase 클라이언트 초기화 실패: {e}", exc_info=True)
                self._supabase_client = None
        else:
            if not SUPABASE_AVAILABLE:
                logger.warning("⚠️ supabase 패키지가 설치되지 않아 Storage 업로드를 사용할 수 없습니다. 'uv sync' 또는 'pip install supabase' 실행 필요")
            elif not Config.SUPABASE_URL:
                logger.warning("⚠️ SUPABASE_URL 환경 변수가 설정되지 않아 Storage 업로드를 사용할 수 없습니다. 로컬 저장만 사용합니다.")
            elif not supabase_key:
                logger.warning("⚠️ SERVICE_ROLE_KEY 또는 SUPABASE_ANON_KEY 환경 변수가 설정되지 않아 Storage 업로드를 사용할 수 없습니다. 로컬 저장만 사용합니다.")
    
    async def cancel(self):
        """
        작업 취소 (필수 추상 메서드 구현)
        """
        logger.info("🛑 PDF2BPMN 작업 취소 요청됨")
        self._cancelled = True
    
    def _check_cancelled(self):
        """
        작업 취소 여부 확인
        취소된 경우 CancelledError 발생
        """
        if self._cancelled:
            raise CancelledError("작업이 사용자에 의해 취소되었습니다.")
    
    def _handle_cancellation(
        self,
        event_queue: EventQueue,
        proc_inst_id: Optional[str],
        task_id: Optional[str],
        job_uuid: str,
        crew_type: str,
        stage: str = ""
    ) -> None:
        """
        작업 취소 이벤트 전송
        """
        if not proc_inst_id or not task_id:
            return
        
        logger.info(f"🛑 작업 취소됨 (단계: {stage})")
        
        cancel_message = "작업이 사용자에 의해 취소되었습니다."
        if stage:
            cancel_message += f" (취소된 단계: {stage})"
        
        cancel_payload = {
            "message": cancel_message,
            "event_type": "task_cancelled",
            "data": {
                "stage": stage,
            },
        }
        
        self._create_and_enqueue_event(
            event_queue=event_queue,
            state=TaskState.failed,
            payload=cancel_payload,
            proc_inst_id=proc_inst_id,
            task_id=task_id,
            job_uuid=job_uuid,
            crew_type=crew_type,
            final=True,
        )
    
    def _extract_context_data(
        self, 
        context: RequestContext
    ) -> Dict[str, Any]:
        """
        컨텍스트에서 필요한 데이터 추출
        """
        context_data = context.get_context_data()
        todo_record = context_data.get("row", {})
        extras = context_data.get("extras", {})
        
        return {
            "proc_inst_id": todo_record.get("root_proc_inst_id") or todo_record.get("proc_inst_id"),
            "task_id": todo_record.get("id"),
            "tenant_id": todo_record.get("tenant_id"),
            "form_id": extras.get("form_id"),
            "form_fields": extras.get("form_fields"),
            "user_input": todo_record.get("user_input", ""),
            "query": todo_record.get("query", ""),
        }
    
    def _is_storage_url(self, path: str) -> bool:
        """
        Supabase Storage URL인지 확인
        
        Args:
            path: 파일 경로 또는 URL
            
        Returns:
            Storage URL 여부
        """
        if not isinstance(path, str):
            return False
        
        # Supabase Storage URL 패턴 확인
        # 예: http://127.0.0.1:54321/storage/v1/object/public/files/uploads/xxx.pdf
        # 또는 https://xxx.supabase.co/storage/v1/object/public/files/uploads/xxx.pdf
        parsed = urlparse(path.strip())
        return (
            parsed.scheme in ('http', 'https') and
            '/storage/v1/object/public/' in parsed.path
        )
    
    def _download_from_storage(self, storage_url: str, task_id: Optional[str] = None) -> str:
        """
        Supabase Storage에서 파일 다운로드
        
        Args:
            storage_url: Supabase Storage public URL
            task_id: 작업 ID (임시 파일명에 사용)
            
        Returns:
            다운로드한 로컬 파일 경로
        """
        try:
            logger.info(f"📥 Supabase Storage에서 파일 다운로드 중: {storage_url}")
            
            # URL에서 파일명 추출
            parsed = urlparse(storage_url)
            filename = os.path.basename(parsed.path)
            if not filename or not filename.endswith('.pdf'):
                # 파일명이 없거나 PDF가 아니면 UUID 기반 파일명 생성
                filename = f"{task_id or uuid.uuid4().hex[:8]}_downloaded.pdf"
            
            # 임시 디렉토리 또는 UPLOAD_DIR에 저장
            download_dir = Config.UPLOAD_DIR / "downloaded"
            download_dir.mkdir(parents=True, exist_ok=True)
            
            local_path = download_dir / filename
            
            # 파일 다운로드
            request = Request(storage_url)
            request.add_header('User-Agent', 'PDF2BPMN-Agent/1.0')
            
            with urlopen(request) as response:
                if response.status != 200:
                    raise ValueError(f"Storage에서 파일 다운로드 실패: HTTP {response.status}")
                
                with open(local_path, 'wb') as f:
                    f.write(response.read())
            
            file_size = local_path.stat().st_size
            logger.info(f"✅ 파일 다운로드 완료: {local_path} ({file_size:,} bytes)")
            
            return str(local_path)
            
        except Exception as e:
            logger.error(f"❌ Storage 파일 다운로드 실패: {e}", exc_info=True)
            raise ValueError(f"Supabase Storage에서 파일을 다운로드할 수 없습니다: {e}")
    
    def _upload_to_storage(
        self,
        local_file_path: str,
        storage_path: str,
        bucket_name: Optional[str] = None
    ) -> str:
        """
        Supabase Storage에 파일 업로드
        
        Args:
            local_file_path: 업로드할 로컬 파일 경로
            storage_path: Storage 내부 경로 (예: "outputs/task_id/bpmn/file.bpmn")
            bucket_name: 버킷 이름 (기본값: Config.SUPABASE_STORAGE_BUCKET)
            
        Returns:
            업로드된 파일의 public URL
        """
        if not self._supabase_client:
            raise ValueError("Supabase 클라이언트가 초기화되지 않았습니다.")
        
        bucket = bucket_name or Config.SUPABASE_STORAGE_BUCKET
        
        try:
            logger.info(f"📤 Supabase Storage에 업로드 중: {local_file_path} -> {bucket}/{storage_path}")
            
            # 파일 읽기
            file_path = Path(local_file_path)
            if not file_path.exists():
                raise FileNotFoundError(f"파일을 찾을 수 없습니다: {local_file_path}")
            
            with open(file_path, 'rb') as f:
                file_data = f.read()
            
            # Storage에 업로드 (덮어쓰기 허용)
            self._supabase_client.storage.from_(bucket).upload(
                path=storage_path,
                file=file_data,
                file_options={
                    "content-type": self._get_content_type(file_path.suffix),
                    "upsert": "true"  # 기존 파일이 있으면 덮어쓰기
                }
            )
            
            # Public URL 생성
            public_url = f"{Config.SUPABASE_URL}/storage/v1/object/public/{bucket}/{storage_path}"
            
            file_size = file_path.stat().st_size
            logger.info(f"✅ Storage 업로드 완료: {public_url} ({file_size:,} bytes)")
            
            return public_url
            
        except Exception as e:
            logger.error(f"❌ Storage 업로드 실패: {e}", exc_info=True)
            raise ValueError(f"Supabase Storage에 파일을 업로드할 수 없습니다: {e}")
    
    def _get_content_type(self, file_ext: str) -> str:
        """파일 확장자에 따른 Content-Type 반환"""
        content_types = {
            '.bpmn': 'application/xml',
            '.dmn': 'application/xml',
            '.md': 'text/markdown',
            '.pdf': 'application/pdf',
            '.xml': 'application/xml',
        }
        return content_types.get(file_ext.lower(), 'application/octet-stream')
    
    def _sanitize_storage_path(self, path: str) -> str:
        """
        Storage 경로를 URL-safe하게 변환
        한글과 특수문자를 제거하고 영문/숫자/언더스코어/하이픈만 사용
        """
        import re
        
        # 경로를 분리
        parts = path.split('/')
        sanitized_parts = []
        
        for part in parts:
            if not part:
                continue
            
            # 파일명 부분만 처리 (확장자 보존)
            if '.' in part:
                name, ext = part.rsplit('.', 1)
                # 한글과 특수문자 제거, 영문/숫자/언더스코어/하이픈만 유지
                sanitized_name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
                # 연속된 언더스코어를 하나로
                sanitized_name = re.sub(r'_+', '_', sanitized_name)
                # 앞뒤 언더스코어 제거
                sanitized_name = sanitized_name.strip('_')
                sanitized_part = f"{sanitized_name}.{ext}" if sanitized_name else f"file.{ext}"
            else:
                # 디렉토리명 처리
                sanitized_part = re.sub(r'[^a-zA-Z0-9_-]', '_', part)
                sanitized_part = re.sub(r'_+', '_', sanitized_part).strip('_')
            
            if sanitized_part:
                sanitized_parts.append(sanitized_part)
        
        return '/'.join(sanitized_parts)
    
    def _extract_pdf_paths_from_form_fields(
        self,
        form_fields: Optional[Dict[str, Any]],
        task_id: Optional[str] = None
    ) -> List[str]:
        """
        form_fields에서 PDF 파일 경로 추출 (visionparser 방식)
        재귀적으로 중첩된 구조를 탐색하여 파일 경로를 찾습니다.
        
        Args:
            form_fields: extras에서 가져온 form_fields 딕셔너리
            task_id: 작업 ID (다운로드 파일명에 사용)
            
        Returns:
            PDF 파일 경로 리스트 (Storage URL 또는 로컬 경로)
        """
        pdf_paths = []
        
        if not form_fields or not isinstance(form_fields, dict):
            return pdf_paths
        
        # 재귀적으로 딕셔너리를 탐색하는 내부 함수
        def _recursive_search(obj: Any, depth: int = 0, max_depth: int = 10, path: str = "") -> None:
            """재귀적으로 객체를 탐색하여 파일 경로 찾기"""
            if depth > max_depth:
                logger.debug(f"  [재귀 탐색] 최대 깊이 도달: {path}")
                return
            
            indent = "  " * depth
            logger.debug(f"{indent}[재귀 탐색 depth={depth}] {path} - 타입: {type(obj).__name__}")
            
            # 문자열인 경우
            if isinstance(obj, str):
                logger.debug(f"{indent}  → 문자열 발견: {obj[:100]}")
                # Storage URL이거나 PDF 파일 경로인지 확인
                is_storage = self._is_storage_url(obj)
                is_pdf = obj.endswith('.pdf')
                logger.debug(f"{indent}    - Storage URL: {is_storage}, PDF 확장자: {is_pdf}")
                if is_storage or is_pdf:
                    if obj not in pdf_paths:  # 중복 방지
                        pdf_paths.append(obj)
                        logger.info(f"{indent}    ✅ 파일 경로 발견! ({len(pdf_paths)}번째): {obj[:100]}")
            
            # 딕셔너리인 경우
            elif isinstance(obj, dict):
                logger.debug(f"{indent}  → 딕셔너리 발견, 키: {list(obj.keys())[:10]}")
                # 파일 경로 관련 키들을 우선 확인
                file_path_keys = [
                    'fullPath', 'full_path', 'fullpath',  # fullPath 추가
                    'url', 'path', 'file_path', 'file_url', 'storage_url',
                    'filePath', 'filepath', 'storagePath', 'storage_path'
                ]
                
                for key in file_path_keys:
                    if key in obj:
                        value = obj[key]
                        logger.debug(f"{indent}    - 키 '{key}' 발견: {str(value)[:100] if isinstance(value, str) else type(value).__name__}")
                        if isinstance(value, str):
                            is_storage = self._is_storage_url(value)
                            is_pdf = value.endswith('.pdf')
                            logger.debug(f"{indent}      - Storage URL: {is_storage}, PDF 확장자: {is_pdf}")
                            if is_storage or is_pdf:
                                if value not in pdf_paths:
                                    pdf_paths.append(value)
                                    logger.info(f"{indent}      ✅ 파일 경로 발견! ({len(pdf_paths)}번째): {value[:100]}")
                
                # 모든 값에 대해 재귀 탐색
                for key, value in obj.items():
                    _recursive_search(value, depth + 1, max_depth, f"{path}.{key}")
            
            # 리스트인 경우
            elif isinstance(obj, list):
                logger.debug(f"{indent}  → 리스트 발견, 길이: {len(obj)}")
                for i, item in enumerate(obj):
                    _recursive_search(item, depth + 1, max_depth, f"{path}[{i}]")
        
        # 재귀 탐색 시작
        logger.info(f"🔍 form_fields 탐색 시작 (타입: {type(form_fields).__name__})")
        logger.debug(f"📋 form_fields 전체 내용:\n{json.dumps(form_fields, ensure_ascii=False, indent=2)}")
        _recursive_search(form_fields, path="root")
        logger.info(f"📋 form_fields에서 {len(pdf_paths)}개의 파일 경로 발견: {pdf_paths}")
        
        return pdf_paths
    
    def _extract_pdf_paths_from_input(
        self,
        user_input: str,
        query: str,
        form_fields: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None
    ) -> List[str]:
        """
        사용자 입력에서 PDF 파일 경로 추출
        우선순위: user_input > query
        Supabase Storage URL인 경우 자동으로 다운로드
        
        Args:
            user_input: todolist의 user_input 컬럼
            query: todolist의 query 컬럼
            form_fields: extras에서 가져온 form_fields (사용 안 함)
            task_id: 작업 ID (다운로드 파일명에 사용)
            
        Returns:
            PDF 파일 경로 리스트 (로컬 경로)
        """
        pdf_paths = []
        
        logger.info("🔍 파일 경로 추출 시작")
        
        # 1순위: user_input에서 JSON 파싱 시도
        if user_input:
            logger.info("📝 user_input 처리 중...")
            try:
                input_data = json.loads(user_input) if isinstance(user_input, str) else user_input
                if isinstance(input_data, dict):
                    if "pdf_path" in input_data:
                        pdf_paths.append(input_data["pdf_path"])
                    elif "pdf_paths" in input_data:
                        if isinstance(input_data["pdf_paths"], list):
                            pdf_paths.extend(input_data["pdf_paths"])
                        else:
                            pdf_paths.append(input_data["pdf_paths"])
            except (json.JSONDecodeError, TypeError):
                if user_input.strip():
                    pdf_paths.append(user_input.strip())
        
        # 2순위: query에서 재귀적 탐색 (강건한 파싱)
        if not pdf_paths and query:
            logger.info("📝 query 처리 중...")
            try:
                query_str = query.strip() if isinstance(query, str) else str(query)
                logger.debug(f"query 원본 (처음 500자): {query_str[:500]}")
                
                json_str = None
                
                # 방법 1: 줄 단위로 파싱 (라벨 줄 건너뛰기)
                lines = query_str.split('\n')
                json_lines = []
                in_json = False
                brace_count = 0
                
                for line in lines:
                    stripped = line.strip()
                    # 빈 줄이나 "[InputData]" 같은 라벨 줄은 건너뛰기
                    if not stripped:
                        continue
                    # [로 시작하고 ]로 끝나는 라벨 줄 건너뛰기 (예: "[InputData]")
                    if stripped.startswith('[') and stripped.endswith(']'):
                        logger.debug(f"라벨 줄 건너뛰기: {stripped}")
                        continue
                    
                    if not in_json and stripped.startswith('{'):
                        in_json = True
                        json_lines = [line]
                        brace_count = stripped.count('{') - stripped.count('}')
                        logger.debug(f"JSON 시작 발견: {stripped[:100]}")
                    elif in_json:
                        json_lines.append(line)
                        brace_count += stripped.count('{') - stripped.count('}')
                        if brace_count <= 0:
                            logger.debug("JSON 끝 발견")
                            break
                
                # JSON 파싱 시도
                if json_lines:
                    json_str = '\n'.join(json_lines)
                    logger.debug(f"추출된 JSON (처음 300자): {json_str[:300]}")
                else:
                    # 방법 2: 전체 텍스트에서 { } 쌍 찾기 (더 강건한 방법)
                    logger.debug("방법 1 실패, 방법 2 시도: 전체 텍스트에서 { } 쌍 찾기")
                    start_idx = query_str.find('{')
                    if start_idx >= 0:
                        brace_count = 0
                        end_idx = start_idx
                        for i in range(start_idx, len(query_str)):
                            if query_str[i] == '{':
                                brace_count += 1
                            elif query_str[i] == '}':
                                brace_count -= 1
                                if brace_count == 0:
                                    end_idx = i + 1
                                    break
                        if brace_count == 0:
                            json_str = query_str[start_idx:end_idx]
                            logger.debug(f"방법 2로 JSON 추출 성공 (길이: {len(json_str)})")
                
                if json_str:
                    try:
                        query_data = json.loads(json_str)
                        if isinstance(query_data, dict):
                            # 재귀적으로 파일 경로 찾기
                            temp_paths = self._extract_pdf_paths_from_form_fields(query_data, task_id)
                            if temp_paths:
                                pdf_paths.extend(temp_paths)
                                logger.info(f"✅ query에서 {len(temp_paths)}개의 파일 경로 발견")
                            else:
                                logger.warning(f"query에서 파일 경로를 찾을 수 없음. query_data 키: {list(query_data.keys())[:10]}")
                        else:
                            logger.warning(f"query_data가 dict가 아님: {type(query_data)}")
                    except json.JSONDecodeError as e:
                        logger.warning(f"query JSON 파싱 실패: {str(e)}, 시도한 JSON (처음 300자): {json_str[:300]}")
                else:
                    logger.warning(f"query에서 JSON 객체를 찾을 수 없음. query 원본 (처음 500자): {query_str[:500]}")
            except Exception as e:
                logger.warning(f"query 처리 중 오류: {e}", exc_info=True)
        
        logger.info(f"📊 추출 결과: {len(pdf_paths)}개의 경로 발견")
        
        # 파일 경로 검증 및 Storage URL 처리
        validated_paths = []
        for path in pdf_paths:
            if not isinstance(path, str) or not path.strip():
                continue
            
            path = path.strip()
            
            # Supabase Storage URL인 경우 다운로드
            if self._is_storage_url(path):
                try:
                    local_path = self._download_from_storage(path, task_id)
                    validated_paths.append(local_path)
                    logger.info(f"✅ 다운로드 완료: {local_path}")
                except Exception as e:
                    logger.error(f"❌ 다운로드 실패: {path}, 오류: {e}")
                    continue
            
            # 로컬 파일 경로인 경우
            else:
                file_path = Path(path)
                if file_path.is_absolute():
                    if file_path.exists():
                        validated_paths.append(str(file_path))
                    else:
                        logger.warning(f"파일 없음: {file_path}")
                else:
                    upload_path = Config.UPLOAD_DIR / file_path
                    if upload_path.exists():
                        validated_paths.append(str(upload_path))
                    elif (Config.OUTPUT_DIR / file_path).exists():
                        validated_paths.append(str(Config.OUTPUT_DIR / file_path))
                    else:
                        logger.warning(f"파일 없음: {path}")
        
        if not validated_paths:
            logger.error(f"❌ 유효한 PDF 파일 경로를 찾을 수 없습니다. (추출된 경로: {len(pdf_paths)}개)")
        
        return validated_paths
    
    def _create_and_enqueue_event(
        self,
        event_queue: EventQueue,
        state: TaskState,
        payload: Dict[str, Any],
        proc_inst_id: Optional[str],
        task_id: Optional[str],
        job_uuid: str,
        crew_type: str = "pdf2bpmn",
        final: bool = False
    ) -> None:
        """
        이벤트 생성 및 큐에 추가
        """
        event = TaskStatusUpdateEvent(
            status={
                "state": state,
                "message": new_agent_text_message(
                    json.dumps(payload, ensure_ascii=False),
                    proc_inst_id,
                    task_id,
                ),
            },
            contextId=proc_inst_id,
            taskId=task_id,
            metadata={
                "event_type": payload.get("event_type", ""),
                "crew_type": crew_type,
                "job_id": job_uuid,
            },
            final=final,
        )
        
        event_queue.enqueue_event(event)
    
    async def _process_step_async(
        self,
        step_name: str,
        step_label: str,
        step_func,
        state: dict,
        event_queue: EventQueue,
        proc_inst_id: str,
        task_id: str,
        job_uuid: str,
        crew_type: str
    ):
        """
        단계별 비동기 처리 및 이벤트 전송
        
        Args:
            step_name: 단계 이름 (예: "ingest_pdf")
            step_label: 단계 라벨 (예: "PDF 파싱")
            step_func: 실행할 함수
            state: 워크플로우 상태
            event_queue: 이벤트 큐
            proc_inst_id: 프로세스 인스턴스 ID
            task_id: 작업 ID
            job_uuid: 작업 UUID
            crew_type: 크루 타입
        """
        try:
            self._check_cancelled()
            
            # 단계 시작 이벤트
            start_payload = {
                "event_type": "task_working",
                "step": step_name,
                "label": step_label,
                "status": "processing",
                "message": f"{step_label} 시작..."
            }
            
            self._create_and_enqueue_event(
                event_queue=event_queue,
                state=TaskState.working,
                payload=start_payload,
                proc_inst_id=proc_inst_id,
                task_id=task_id,
                job_uuid=job_uuid,
                crew_type=crew_type,
                final=False
            )
            
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                self._executor,
                step_func,
                state
            )
            state.update(result)
            
            # 단계 완료 이벤트
            complete_payload = {
                "event_type": "task_working",
                "step": step_name,
                "label": step_label,
                "status": "completed",
                "message": f"{step_label} 완료"
            }
            
            self._create_and_enqueue_event(
                event_queue=event_queue,
                state=TaskState.working,
                payload=complete_payload,
                proc_inst_id=proc_inst_id,
                task_id=task_id,
                job_uuid=job_uuid,
                crew_type=crew_type,
                final=False
            )
            
        except CancelledError:
            self._handle_cancellation(
                event_queue, proc_inst_id, task_id, job_uuid, crew_type, step_label
            )
            raise
        except Exception as e:
            logger.error(
                f"❌ {step_label} 단계 오류: {type(e).__name__}: {str(e)}",
                exc_info=True
            )
            
            error_payload = {
                "event_type": "task_error",
                "message": str(e),
                "data": {
                    "stage": step_name,
                    "error_type": type(e).__name__,
                    "error_message": str(e),
                },
            }
            
            self._create_and_enqueue_event(
                event_queue=event_queue,
                state=TaskState.failed,
                payload=error_payload,
                proc_inst_id=proc_inst_id,
                task_id=task_id,
                job_uuid=job_uuid,
                crew_type=crew_type,
                final=True
            )
            raise
    
    async def _save_final_artifacts(
        self,
        state: dict,
        task_id: str,
        proc_inst_id: str
    ) -> Dict[str, Any]:
        """
        최종 결과물 저장 및 Storage 업로드
        로컬에 임시 저장 후 Supabase Storage에 업로드하고 URL 반환
        
        Args:
            state: 워크플로우 상태
            task_id: 작업 ID
            proc_inst_id: 프로세스 인스턴스 ID
            
        Returns:
            파일 경로 정보 딕셔너리 (Storage URL 포함)
        """
        # 작업별 디렉토리 생성 (임시 저장용)
        task_output_dir = Config.OUTPUT_DIR / task_id
        task_output_dir.mkdir(parents=True, exist_ok=True)
        
        # Storage 경로 기본값
        storage_base_path = f"outputs/{task_id}"
        use_storage = self._supabase_client is not None
        
        if not use_storage:
            logger.info("ℹ️ Storage 클라이언트가 없어 로컬 저장만 사용합니다.")
        else:
            logger.info(f"📤 Storage 업로드 사용: {storage_base_path}")
        
        # BPMN 파일들 저장 및 업로드
        bpmn_files = {}
        bpmn_xmls = state.get("bpmn_xmls", {})
        
        bpmn_dir = task_output_dir / "bpmn"
        bpmn_dir.mkdir(parents=True, exist_ok=True)
        
        for proc_id, bpmn_xml in bpmn_xmls.items():
            # 파일명 생성
            process_name = state.get("processes", [])
            proc_name = "process"
            for proc in process_name:
                if proc.proc_id == proc_id:
                    proc_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in proc.name)[:50]
                    break
            
            file_name = f"process_{proc_name}_{proc_id[:8]}.bpmn"
            file_path = bpmn_dir / file_name
            
            # 로컬 파일 저장 (임시)
            file_path.write_text(bpmn_xml, encoding="utf-8")
            
            file_info = {
                "file_name": file_name,
                "file_size": file_path.stat().st_size
            }
            
            # Storage에 업로드
            if use_storage:
                try:
                    storage_path = f"{storage_base_path}/bpmn/{file_name}"
                    # Storage 경로를 URL-safe하게 변환
                    sanitized_storage_path = self._sanitize_storage_path(storage_path)
                    storage_url = self._upload_to_storage(str(file_path), sanitized_storage_path)
                    file_info["storage_url"] = storage_url
                    file_info["storage_path"] = sanitized_storage_path
                    file_info["file_path"] = None  # Storage 사용 시 로컬 경로는 None
                except Exception as e:
                    logger.warning(f"⚠️ BPMN 파일 Storage 업로드 실패 ({file_name}): {e}, 로컬 경로 사용")
                    file_info["file_path"] = str(file_path)
                    file_info["storage_url"] = None
            else:
                file_info["file_path"] = str(file_path)
                file_info["storage_url"] = None
            
            bpmn_files[proc_id] = file_info
        
        # DMN 파일 저장 및 업로드
        dmn_file = None
        if state.get("dmn_xml"):
            dmn_dir = task_output_dir / "dmn"
            dmn_dir.mkdir(parents=True, exist_ok=True)
            
            dmn_path = dmn_dir / "decisions.dmn"
            dmn_path.write_text(state["dmn_xml"], encoding="utf-8")
            
            dmn_file = {
                "file_name": "decisions.dmn",
                "file_size": dmn_path.stat().st_size
            }
            
            # Storage에 업로드
            if use_storage:
                try:
                    storage_path = f"{storage_base_path}/dmn/decisions.dmn"
                    # Storage 경로를 URL-safe하게 변환
                    sanitized_storage_path = self._sanitize_storage_path(storage_path)
                    storage_url = self._upload_to_storage(str(dmn_path), sanitized_storage_path)
                    dmn_file["storage_url"] = storage_url
                    dmn_file["storage_path"] = sanitized_storage_path
                    dmn_file["file_path"] = None
                except Exception as e:
                    logger.warning(f"⚠️ DMN 파일 Storage 업로드 실패: {e}, 로컬 경로 사용")
                    dmn_file["file_path"] = str(dmn_path)
                    dmn_file["storage_url"] = None
            else:
                dmn_file["file_path"] = str(dmn_path)
                dmn_file["storage_url"] = None
        
        # Skill 파일들 저장 및 업로드
        skill_files = {}
        skill_docs = state.get("skill_docs", {})
        if skill_docs:
            skills_dir = task_output_dir / "skills"
            skills_dir.mkdir(parents=True, exist_ok=True)
            
            for skill_id, skill_content in skill_docs.items():
                skill_path = skills_dir / f"{skill_id}.skill.md"
                skill_path.write_text(skill_content, encoding="utf-8")
                
                skill_info = {
                    "file_name": skill_path.name,
                    "file_size": skill_path.stat().st_size
                }
                
                # Storage에 업로드
                if use_storage:
                    try:
                        storage_path = f"{storage_base_path}/skills/{skill_id}.skill.md"
                        # Storage 경로를 URL-safe하게 변환
                        sanitized_storage_path = self._sanitize_storage_path(storage_path)
                        storage_url = self._upload_to_storage(str(skill_path), sanitized_storage_path)
                        skill_info["storage_url"] = storage_url
                        skill_info["storage_path"] = sanitized_storage_path
                        skill_info["file_path"] = None
                    except Exception as e:
                        logger.warning(f"⚠️ Skill 파일 Storage 업로드 실패 ({skill_id}): {e}, 로컬 경로 사용")
                        skill_info["file_path"] = str(skill_path)
                        skill_info["storage_url"] = None
                else:
                    skill_info["file_path"] = str(skill_path)
                    skill_info["storage_url"] = None
                
                skill_files[skill_id] = skill_info
        
        return {
            "task_id": task_id,
            "bpmn_files": bpmn_files,
            "dmn_file": dmn_file,
            "skill_files": skill_files,
            "output_base": storage_base_path if use_storage else str(task_output_dir),
            "storage_type": "supabase" if use_storage else "local"
        }
    
    async def execute(self, context: RequestContext, event_queue: EventQueue):
        """
        PDF to BPMN 변환 파이프라인 실행
        
        Args:
            context: 요청 컨텍스트 (사용자 입력, DB row 정보 등 포함)
            event_queue: 이벤트 전송 큐
        """
        # 취소 플래그 초기화
        self._cancelled = False
        
        # proc_inst_id와 task_id 초기화
        proc_inst_id: Optional[str] = None
        task_id: Optional[str] = None
        
        # 작업 단위 식별자 & crew_type 정의
        job_uuid = str(uuid.uuid4())
        crew_type = "pdf2bpmn"
        
        # ========== 단계 1: 초기화 및 컨텍스트 추출 ==========
        try:
            logger.info("=" * 80)
            logger.info("🚀 PDF2BPMN 파이프라인 실행 시작")
            logger.info("=" * 80)
            
            # 컨텍스트 데이터 추출
            context_data = context.get_context_data()
            todo_record = context_data.get("row", {})
            
            # 진단 로깅: 받은 데이터 확인
            logger.info("📋 받은 컨텍스트 데이터:")
            logger.info(f"   - task_id: {todo_record.get('id')}")
            logger.info(f"   - proc_inst_id: {todo_record.get('proc_inst_id')}")
            logger.info(f"   - agent_mode: {todo_record.get('agent_mode')}")
            logger.info(f"   - agent_orch: {todo_record.get('agent_orch')}")
            logger.info(f"   - status: {todo_record.get('status')}")
            logger.info(f"   - query 존재: {bool(todo_record.get('query'))}")
            logger.info(f"   - user_input 존재: {bool(todo_record.get('user_input'))}")
            
            ctx_data = self._extract_context_data(context)
            proc_inst_id = ctx_data["proc_inst_id"]
            task_id = ctx_data["task_id"]
            tenant_id = ctx_data.get("tenant_id")
            user_input = ctx_data.get("user_input", "")
            query = ctx_data.get("query", "")
            form_fields = ctx_data.get("form_fields")
            
            self._check_cancelled()
            
            # PDF 파일 경로 추출 (우선순위: form_fields > user_input > query)
            # Storage URL인 경우 자동 다운로드
            logger.info(f"🔍 파일 경로 추출 시작 - form_fields: {form_fields is not None}, user_input: {bool(user_input)}, query: {bool(query)}")
            if form_fields:
                logger.debug(f"📋 form_fields 내용: {json.dumps(form_fields, ensure_ascii=False, indent=2)[:1000]}")
            
            pdf_paths = self._extract_pdf_paths_from_input(user_input, query, form_fields, task_id)
            
            if not pdf_paths:
                error_msg = (
                    "PDF 파일 경로를 찾을 수 없습니다.\n"
                    f"  - form_fields: {form_fields is not None} ({json.dumps(form_fields, ensure_ascii=False)[:200] if form_fields else 'None'})\n"
                    f"  - user_input: {user_input[:200] if user_input else 'None'}\n"
                    f"  - query: {query[:200] if query else 'None'}\n"
                    "form_fields의 attachment.fullPath 또는 user_input에 PDF 파일 경로를 포함해주세요."
                )
                logger.error(error_msg)
                raise ValueError(error_msg)
            
            logger.info(
                f"Context 정보 - proc_inst_id: {proc_inst_id}, "
                f"task_id: {task_id}, tenant_id: {tenant_id}, "
                f"PDF 파일: {len(pdf_paths)}개"
            )
            
            # task_started 이벤트 전송 (필수 필드 포함)
            start_message_text = f"🚀 PDF2BPMN 파이프라인 시작\n📁 처리할 PDF 파일: {len(pdf_paths)}개"
            if len(pdf_paths) <= 3:
                start_message_text += "\n   - " + "\n   - ".join(pdf_paths)
            else:
                start_message_text += "\n   - " + "\n   - ".join(pdf_paths[:3]) + f"\n   - ... 외 {len(pdf_paths) - 3}개"
            
            start_payload = {
                "event_type": "task_started",
                "goal": "PDF 문서에서 프로세스, 태스크, 역할을 추출하고 BPMN, DMN, Skill 문서를 자동 생성합니다",
                "name": "PDF2BPMN",
                "role": "프로세스 분석 및 BPMN 변환 전문가",
                "agent_profile": "/images/chat-icon.png",
                "files": pdf_paths,
                "files_count": len(pdf_paths),
                "message": start_message_text,
            }
            
            self._create_and_enqueue_event(
                event_queue=event_queue,
                state=TaskState.submitted,
                payload=start_payload,
                proc_inst_id=proc_inst_id,
                task_id=task_id,
                job_uuid=job_uuid,
                crew_type=crew_type,
                final=False,
            )
            
            # 초기 상태 생성
            state = {
                "pdf_paths": pdf_paths,
                "documents": [],
                "sections": [],
                "reference_chunks": [],
                "processes": [],
                "tasks": [],
                "roles": [],
                "gateways": [],
                "events": [],
                "skills": [],
                "dmn_decisions": [],
                "dmn_rules": [],
                "evidences": [],
                "open_questions": [],
                "resolved_questions": [],
                "current_question": None,
                "user_answer": None,
                "confidence_threshold": 0.8,
                "current_step": "ingest_pdf",
                "error": None,
                "bpmn_xml": None,
                "bpmn_xmls": {},
                "bpmn_files": {},
                "skill_docs": {},
                "dmn_xml": None
            }
            
        except CancelledError:
            self._handle_cancellation(
                event_queue, proc_inst_id, task_id, job_uuid, crew_type, "초기화"
            )
            return
        except Exception as e:
            logger.error(
                f"❌ 초기화 단계 오류: {type(e).__name__}: {str(e)}",
                exc_info=True
            )
            if proc_inst_id and task_id:
                error_payload = {
                    "event_type": "task_error",
                    "message": str(e),
                    "data": {
                        "stage": "initialization",
                        "error_type": type(e).__name__,
                        "error_message": str(e),
                    },
                }
                self._create_and_enqueue_event(
                    event_queue=event_queue,
                    state=TaskState.failed,
                    payload=error_payload,
                    proc_inst_id=proc_inst_id,
                    task_id=task_id,
                    job_uuid=job_uuid,
                    crew_type=crew_type,
                    final=True,
                )
            raise
        
        # ========== 단계 2-9: 워크플로우 단계별 처리 ==========
        try:
            # Neo4j 스키마 초기화
            self._check_cancelled()
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self._executor,
                self.workflow.neo4j.init_schema
            )
            
            # 각 단계별 비동기 처리
            await self._process_step_async(
                "ingest_pdf", "PDF 파싱",
                self.workflow.ingest_pdf,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "segment_sections", "섹션 분석 및 임베딩",
                self.workflow.segment_sections,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "extract_candidates", "엔티티 추출",
                self.workflow.extract_candidates,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "normalize_entities", "정규화 및 중복 제거",
                self.workflow.normalize_entities,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "generate_skills", "Agent Skill 문서 생성",
                self.workflow.generate_skills,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "generate_dmn", "DMN 생성",
                self.workflow.generate_dmn,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "assemble_bpmn", "BPMN 생성",
                self.workflow.assemble_bpmn,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
            await self._process_step_async(
                "export_artifacts", "결과 저장",
                self.workflow.export_artifacts,
                state, event_queue, proc_inst_id, task_id, job_uuid, crew_type
            )
            
        except CancelledError:
            self._handle_cancellation(
                event_queue, proc_inst_id, task_id, job_uuid, crew_type, "워크플로우 실행"
            )
            return
        except Exception as e:
            logger.error(
                f"❌ 워크플로우 실행 오류: {type(e).__name__}: {str(e)}",
                exc_info=True
            )
            if proc_inst_id and task_id:
                error_payload = {
                    "event_type": "task_error",
                    "message": str(e),
                    "data": {
                        "stage": "workflow_execution",
                        "error_type": type(e).__name__,
                        "error_message": str(e),
                    },
                }
                self._create_and_enqueue_event(
                    event_queue=event_queue,
                    state=TaskState.failed,
                    payload=error_payload,
                    proc_inst_id=proc_inst_id,
                    task_id=task_id,
                    job_uuid=job_uuid,
                    crew_type=crew_type,
                    final=True,
                )
            raise
        finally:
            # Neo4j 연결 종료
            try:
                self.workflow.neo4j.close()
            except Exception:
                pass
        
        # ========== 단계 10: 최종 결과 저장 및 이벤트 전송 ==========
        try:
            self._check_cancelled()
            
            logger.info("💾 최종 결과 저장 중")
            
            # 파일 저장 및 경로 수집
            files_info = await self._save_final_artifacts(state, task_id, proc_inst_id)
            
            # 통계 정보 수집
            processes = state.get("processes", [])
            tasks = state.get("tasks", [])
            roles = state.get("roles", [])
            gateways = state.get("gateways", [])
            decisions = state.get("dmn_decisions", [])
            
            # task_completed 이벤트 전송
            complete_message_text = (
                f"✅ PDF2BPMN 파이프라인 완료\n"
                f"   - 프로세스: {len(processes)}개\n"
                f"   - 태스크: {len(tasks)}개\n"
                f"   - 역할: {len(roles)}개\n"
                f"   - 게이트웨이: {len(gateways)}개\n"
                f"   - 의사결정: {len(decisions)}개"
            )
            
            complete_payload = {
                "message": complete_message_text,
                "event_type": "task_completed",
                "result": {
                    "processes_count": len(processes),
                    "tasks_count": len(tasks),
                    "roles_count": len(roles),
                    "gateways_count": len(gateways),
                    "decisions_count": len(decisions),
                }
            }
            
            self._create_and_enqueue_event(
                event_queue=event_queue,
                state=TaskState.completed,
                payload=complete_payload,
                proc_inst_id=proc_inst_id,
                task_id=task_id,
                job_uuid=job_uuid,
                crew_type=crew_type,
                final=True,
            )
            
            # TaskArtifactUpdateEvent 전송 (최종 결과)
            # BPMN XML 내용도 포함하여 저장
            
            # Storage URL 우선, 없으면 로컬 경로 사용
            def get_file_url(file_info: Dict[str, Any]) -> Optional[str]:
                """파일 정보에서 URL 추출 (Storage URL 우선)"""
                if not file_info:
                    return None
                return file_info.get("storage_url") or file_info.get("file_path")
            
            # BPMN XML 내용 가져오기
            bpmn_xmls = state.get("bpmn_xmls", {})
            
            # PDF 전체 요약으로 추출된 mega_process 가져오기 (이미 추출 단계에서 완료됨)
            pdf_mega_process = state.get("pdf_mega_process")
            documents = state.get("documents", [])
            
            # fallback: pdf_mega_process가 없으면 문서 제목 사용
            if not pdf_mega_process or pdf_mega_process == "":
                if documents and len(documents) > 0:
                    pdf_mega_process = documents[0].title if hasattr(documents[0], 'title') else None
                    if not pdf_mega_process or pdf_mega_process == "":
                        pdf_mega_process = Path(documents[0].source).stem if hasattr(documents[0], 'source') else None
                logger.info(f"📄 PDF 문서 제목 사용 (Mega Process fallback): {pdf_mega_process}")
            else:
                logger.info(f"📄 PDF 전체 요약 결과 사용 (Mega Process): {pdf_mega_process}")
            
            # BPMN XML → processDefinition JSON 변환기 초기화
            converter = BPMNToJSONConverter()
            
            # 각 프로세스별로 processDefinition 생성
            process_definitions = {}
            for proc in processes:
                proc_id = proc.proc_id
                bpmn_xml = bpmn_xmls.get(proc_id)
                
                if bpmn_xml:
                    try:
                        logger.info(f"🔄 BPMN XML → processDefinition 변환 중: {proc.name}")
                        process_definition = converter.convert(
                            bpmn_xml=bpmn_xml,
                            process_definition_id=proc_id,
                            process_name=proc.name
                        )
                        
                        # participants.name을 processDefinitionName에 설정
                        if process_definition.get("participants") and isinstance(process_definition["participants"], dict):
                            participants_name = process_definition["participants"].get("name")
                            if participants_name:
                                process_definition["processDefinitionName"] = participants_name
                        
                        process_definitions[proc_id] = process_definition
                        logger.info(f"✅ processDefinition 변환 완료: {proc.name}")
                        
                        # proc_def 테이블에 저장
                        if self._supabase_client and tenant_id:
                            try:
                                logger.info(f"💾 proc_def 테이블에 저장 중: {proc.name}")
                                
                                # proc_def_id 결정 (우선순위: proc.proc_def_id > 프로세스 이름 기반 생성)
                                proc_def_table_id = proc.proc_def_id
                                if not proc_def_table_id:
                                    # proc_def_id가 없으면 프로세스 이름을 기반으로 생성 (간단한 fallback)
                                    # 실제로는 LLM이 추출한 process_id를 사용하는 것이 권장됨
                                    import re
                                    # 한국어/영어를 포함한 프로세스 이름을 snake_case로 변환 시도
                                    name = process_definition.get("processDefinitionName", proc.name)
                                    # 영문/숫자는 유지, 한글/특수문자는 언더스코어로 변환 후 정리
                                    proc_def_table_id = re.sub(r'[^\w\s-]', '', name)  # 특수문자 제거
                                    proc_def_table_id = re.sub(r'[-\s]+', '_', proc_def_table_id)  # 공백/하이픈을 언더스코어로
                                    proc_def_table_id = proc_def_table_id.lower().strip('_')  # 소문자 변환, 양끝 언더스코어 제거
                                    if not proc_def_table_id:
                                        # 변환 실패 시 UUID의 앞부분 사용
                                        proc_def_table_id = proc_id.replace('-', '_')[:30]
                                    logger.info(f"   - proc_def_id가 없어 프로세스 이름 기반으로 생성: {proc_def_table_id}")
                                else:
                                    logger.info(f"   - 추출된 proc_def_id 사용: {proc_def_table_id}")
                                
                                process_def_record = {
                                    "id": proc_def_table_id,  # proc_def 테이블의 id는 snake_case 형식
                                    "name": process_definition.get("processDefinitionName", proc.name),
                                    "definition": process_definition,  # dict 객체를 직접 전달 (Supabase가 자동으로 JSONB로 변환)
                                    "bpmn": bpmn_xml,
                                    "uuid": str(uuid.uuid4()),
                                    "tenant_id": tenant_id,
                                    "isdeleted": False,
                                    "owner": None,
                                    "type": "bpmn",
                                }
                                
                                # proc_def 테이블에 저장 (uuid가 primary key)
                                # 먼저 동일 id와 tenant_id로 기존 레코드 확인
                                existing_proc = self._supabase_client.table("proc_def").select(
                                    "uuid"
                                ).eq("id", proc_def_table_id).eq("tenant_id", tenant_id).execute()
                                
                                if existing_proc.data and len(existing_proc.data) > 0:
                                    # 기존 레코드가 있으면 uuid를 사용하여 업데이트
                                    existing_uuid = existing_proc.data[0].get("uuid")
                                    process_def_record["uuid"] = existing_uuid
                                    self._supabase_client.table("proc_def").update(
                                        process_def_record
                                    ).eq("uuid", existing_uuid).execute()
                                    logger.info(f"✅ proc_def 테이블 업데이트 완료: {proc.name}")
                                else:
                                    # 신규 레코드 삽입
                                    self._supabase_client.table("proc_def").insert(
                                        process_def_record
                                    ).execute()
                                    logger.info(f"✅ proc_def 테이블 저장 완료: {proc.name}")
                                
                                # configuration 테이블의 proc_map 업데이트
                                logger.info(f"💾 configuration.proc_map 업데이트 중: {proc.name}")
                                
                                # Mega Process 결정 (우선순위: 이미 추출된 proc.mega_process_id > PDF 전체 요약 > 문서 제목 > "미분류")
                                mega_process_id = proc.mega_process_id
                                if not mega_process_id or mega_process_id == "":
                                    mega_process_id = pdf_mega_process
                                if not mega_process_id or mega_process_id == "":
                                    mega_process_id = "미분류"
                                
                                # Major Process 결정 (프로세스의 major_process_id 사용, 없으면 null)
                                major_process_id = proc.major_process_id
                                if major_process_id == "":
                                    major_process_id = None
                                
                                logger.info(f"   - Mega Process: {mega_process_id} (PDF 전체를 묶는 최상단)")
                                logger.info(f"   - Major Process: {major_process_id or '없음'} (중간 분류)")
                                
                                # 기존 proc_map 조회 (key='proc_map')
                                config_response = self._supabase_client.table("configuration").select(
                                    "uuid, value"
                                ).eq("key", "proc_map").eq("tenant_id", tenant_id).execute()
                                
                                # proc_map 가져오기
                                proc_map = {}
                                proc_map_uuid = None
                                
                                if config_response.data and len(config_response.data) > 0:
                                    proc_map_uuid = config_response.data[0].get("uuid")
                                    existing_value = config_response.data[0].get("value")
                                    if existing_value:
                                        if isinstance(existing_value, str):
                                            proc_map = json.loads(existing_value)
                                        else:
                                            proc_map = existing_value
                                
                                # proc_map 구조 초기화 (mega_proc_list를 최상단으로 사용)
                                if not proc_map.get("mega_proc_list"):
                                    proc_map["mega_proc_list"] = []
                                
                                # 계층 구조에 맞춰서 처리: Mega → Major → Sub 순서
                                # 1. Mega Process 찾기 또는 생성
                                mega_proc = None
                                for mega in proc_map["mega_proc_list"]:
                                    if mega.get("id") == mega_process_id or mega.get("name") == mega_process_id:
                                        mega_proc = mega
                                        break
                                
                                if not mega_proc:
                                    mega_proc = {
                                        "id": mega_process_id,
                                        "name": mega_process_id,
                                        "major_proc_list": []
                                    }
                                    proc_map["mega_proc_list"].append(mega_proc)
                                    logger.info(f"   - 새 Mega 프로세스 생성: {mega_process_id}")
                                
                                # 2. Major Process 찾기 또는 생성 (같은 Mega 내에서)
                                if major_process_id:
                                    # Major Process가 있는 경우
                                    if not mega_proc.get("major_proc_list"):
                                        mega_proc["major_proc_list"] = []
                                    
                                    major_proc = None
                                    for major in mega_proc["major_proc_list"]:
                                        if major.get("id") == major_process_id or major.get("name") == major_process_id:
                                            major_proc = major
                                            break
                                    
                                    if not major_proc:
                                        major_proc = {
                                            "id": major_process_id,
                                            "name": major_process_id,
                                            "sub_proc_list": []
                                        }
                                        mega_proc["major_proc_list"].append(major_proc)
                                        logger.info(f"   - 새 Major 프로세스 생성: {major_process_id}")
                                    
                                    # 서브 프로세스 리스트 초기화
                                    if not major_proc.get("sub_proc_list"):
                                        major_proc["sub_proc_list"] = []
                                    
                                    # 3. 같은 Mega/Major 조합 내에서만 Sub Process 중복 확인
                                    process_exists = False
                                    for sub_proc in major_proc["sub_proc_list"]:
                                        if sub_proc.get("id") == proc_def_table_id:
                                            # 기존 프로세스는 이름만 업데이트
                                            sub_proc["name"] = process_definition.get("processDefinitionName", proc.name)
                                            process_exists = True
                                            logger.info(f"   - 기존 프로세스 업데이트: {proc.name} → {mega_process_id}/{major_process_id}")
                                            break
                                    
                                    # 중복이 아니면 추가
                                    if not process_exists:
                                        major_proc["sub_proc_list"].append({
                                            "id": proc_def_table_id,
                                            "name": process_definition.get("processDefinitionName", proc.name),
                                            "path": proc_def_table_id,
                                            "new": True
                                        })
                                        logger.info(f"   - 프로세스 추가 완료: {proc.name} → {mega_process_id}/{major_process_id}")
                                else:
                                    # Major Process가 없는 경우 - "미분류" Major Process 사용
                                    if not mega_proc.get("major_proc_list"):
                                        mega_proc["major_proc_list"] = []
                                    
                                    unclassified_major = None
                                    for major in mega_proc["major_proc_list"]:
                                        if major.get("id") == "unclassified_major" or major.get("name") == "미분류":
                                            unclassified_major = major
                                            break
                                    
                                    if not unclassified_major:
                                        unclassified_major = {
                                            "id": "unclassified_major",
                                            "name": "미분류",
                                            "sub_proc_list": []
                                        }
                                        mega_proc["major_proc_list"].append(unclassified_major)
                                    
                                    # 서브 프로세스 리스트 초기화
                                    if not unclassified_major.get("sub_proc_list"):
                                        unclassified_major["sub_proc_list"] = []
                                    
                                    # 3. 같은 Mega/미분류 조합 내에서만 Sub Process 중복 확인
                                    process_exists = False
                                    for sub_proc in unclassified_major["sub_proc_list"]:
                                        if sub_proc.get("id") == proc_def_table_id:
                                            # 기존 프로세스는 이름만 업데이트
                                            sub_proc["name"] = process_definition.get("processDefinitionName", proc.name)
                                            process_exists = True
                                            logger.info(f"   - 기존 프로세스 업데이트: {proc.name} → {mega_process_id}/미분류")
                                            break
                                    
                                    # 중복이 아니면 추가
                                    if not process_exists:
                                        unclassified_major["sub_proc_list"].append({
                                            "id": proc_def_table_id,
                                            "name": process_definition.get("processDefinitionName", proc.name),
                                            "path": proc_def_table_id,
                                            "new": True
                                        })
                                        logger.info(f"   - 프로세스 추가 완료: {proc.name} → {mega_process_id}/미분류")
                                
                                # configuration 테이블에 upsert
                                config_record = {
                                    "uuid": proc_map_uuid or str(uuid.uuid4()),
                                    "key": "proc_map",
                                    "value": proc_map,
                                    "tenant_id": tenant_id
                                }
                                
                                if proc_map_uuid:
                                    # 기존 레코드 업데이트
                                    self._supabase_client.table("configuration").update(
                                        {"value": proc_map}
                                    ).eq("uuid", proc_map_uuid).execute()
                                else:
                                    # 신규 레코드 삽입
                                    self._supabase_client.table("configuration").insert(
                                        config_record
                                    ).execute()
                                
                                logger.info(f"✅ configuration.proc_map 업데이트 완료: {proc.name}")
                                
                            except Exception as e:
                                logger.error(f"❌ 데이터베이스 저장 실패 ({proc.name}): {e}", exc_info=True)
                                # 저장 실패해도 계속 진행
                        
                    except Exception as e:
                        logger.error(f"❌ processDefinition 변환 실패 ({proc.name}): {e}", exc_info=True)
                        process_definitions[proc_id] = None
            
            artifact_payload = {
                "bpmn_result": {
                    "task_id": files_info.get("task_id"),
                    "output_base": files_info.get("output_base"),
                    "storage_type": files_info.get("storage_type"),
                    "processes": [
                        {
                            "process_id": proc.proc_id,
                            "name": proc.name,
                            "bpmn_file": get_file_url(files_info["bpmn_files"].get(proc.proc_id, {})),
                            "bpmn_file_name": files_info["bpmn_files"].get(proc.proc_id, {}).get("file_name"),
                            "bpmn_storage_path": files_info["bpmn_files"].get(proc.proc_id, {}).get("storage_path"),
                            "bpmn_content": bpmn_xmls.get(proc.proc_id),  # BPMN XML 내용
                            "process_definition": process_definitions.get(proc.proc_id),  # processDefinition JSON 추가
                            "statistics": {
                                "tasks": len([t for t in tasks if t.process_id == proc.proc_id]),
                                "roles": len(set(
                                    self.workflow.task_role_map.get(t.task_id)
                                    for t in tasks
                                    if t.process_id == proc.proc_id
                                    and self.workflow.task_role_map.get(t.task_id)
                                )),
                            }
                        }
                        for proc in processes
                    ],
                    "dmn": {
                        "file": get_file_url(files_info["dmn_file"]) if files_info["dmn_file"] else None,
                        "file_name": files_info["dmn_file"].get("file_name") if files_info["dmn_file"] else None,
                        "storage_path": files_info["dmn_file"].get("storage_path") if files_info["dmn_file"] else None
                    } if files_info["dmn_file"] else None,
                    "skills": {
                        skill_id: {
                            "file": get_file_url(skill_info),
                            "file_name": skill_info.get("file_name"),
                            "storage_path": skill_info.get("storage_path")
                        }
                        for skill_id, skill_info in files_info["skill_files"].items()
                    }
                },
                "metadata": {
                    "task_id": task_id,
                    "proc_inst_id": proc_inst_id,
                    "completed_at": datetime.now().isoformat(),
                    "statistics": {
                        "processes": len(processes),
                        "tasks": len(tasks),
                        "roles": len(roles),
                        "gateways": len(gateways),
                        "decisions": len(decisions),
                    }
                }
            }
            
            # JSON 직렬화 (표준: \n이 이스케이프됨)
            artifact_json = json.dumps(artifact_payload, ensure_ascii=False)
            
            # 참고: JSON 표준상 \n은 이스케이프되어 저장되지만,
            # DB가 JSONB/TEXT 타입으로 저장하면 실제 개행 문자로 조회될 수 있습니다.
            # JSON 파싱 시 자동으로 실제 개행 문자로 변환됩니다.
            
            artifact_size = len(artifact_json.encode('utf-8'))
            logger.info(f"✅ Artifact JSON 크기: {artifact_size / 1024:.2f}KB (BPMN XML 내용 포함)")
            
            artifact = new_text_artifact(
                name="bpmn_result",
                description="BPMN 생성 완료 - Storage URL 포함",
                text=artifact_json,
            )
            
            event_queue.enqueue_event(
                TaskArtifactUpdateEvent(
                    artifact=artifact,
                    lastChunk=True,
                    contextId=proc_inst_id,
                    taskId=task_id,
                )
            )
            
            
            logger.info("✅ PDF2BPMN 파이프라인 완료")
            
        except CancelledError:
            self._handle_cancellation(
                event_queue, proc_inst_id, task_id, job_uuid, crew_type, "결과 저장"
            )
            return
        except Exception as e:
            logger.error(
                f"❌ 결과 저장 단계 오류: {type(e).__name__}: {str(e)}",
                exc_info=True
            )
            if proc_inst_id and task_id:
                error_payload = {
                    "event_type": "task_error",
                    "message": str(e),
                    "data": {
                        "stage": "result_saving",
                        "error_type": type(e).__name__,
                        "error_message": str(e),
                    },
                }
                self._create_and_enqueue_event(
                    event_queue=event_queue,
                    state=TaskState.failed,
                    payload=error_payload,
                    proc_inst_id=proc_inst_id,
                    task_id=task_id,
                    job_uuid=job_uuid,
                    crew_type=crew_type,
                    final=True,
                )
            raise

