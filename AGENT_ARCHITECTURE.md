# PDF2BPMN Agent 아키텍처 문서

## 목차
1. [개요](#개요)
2. [시스템 구조](#시스템-구조)
3. [데이터 흐름](#데이터-흐름)
4. [입력 데이터 구조](#입력-데이터-구조)
5. [출력 데이터 구조](#출력-데이터-구조)
6. [확장 가능한 구조](#확장-가능한-구조)

---

## 개요

PDF2BPMN Agent는 **ProcessGPT Agent SDK (a2a-sdk)**를 기반으로 구현된 에이전트입니다. 
Supabase의 `todolist` 테이블에서 작업을 폴링하여 PDF 문서를 BPMN, DMN, Skill 문서로 변환합니다.

### 핵심 컴포넌트

- **ProcessGPTAgentServer**: 작업 폴링 및 실행 관리
- **PDF2BPMNExecutor**: 실제 변환 로직 실행
- **PDF2BPMNWorkflow**: PDF → BPMN 변환 워크플로우

---

## 시스템 구조

```
┌─────────────────────────────────────────────────────────────┐
│                    ProcessGPT Agent SDK                      │
│                  (process-gpt-agent-sdk)                     │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐  │
│  │         ProcessGPTAgentServer                         │  │
│  │  - todolist 테이블 폴링 (5초 간격)                    │  │
│  │  - agent_type='pdf2bpmn' 필터링                       │  │
│  │  - status='pending' 작업만 처리                        │  │
│  └──────────────────────────────────────────────────────┘  │
│                          │                                   │
│                          ▼                                   │
│  ┌──────────────────────────────────────────────────────┐  │
│  │         PDF2BPMNExecutor                              │  │
│  │  - AgentExecutor 인터페이스 구현                       │  │
│  │  - execute() 메서드로 변환 파이프라인 실행             │  │
│  └──────────────────────────────────────────────────────┘  │
│                          │                                   │
│                          ▼                                   │
│  ┌──────────────────────────────────────────────────────┐  │
│  │         PDF2BPMNWorkflow                              │  │
│  │  - PDF 파싱, 엔티티 추출, BPMN 생성                   │  │
│  └──────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────┐
│                    Supabase Database                         │
│                                                              │
│  ┌──────────────┐      ┌──────────────┐                    │
│  │   todolist   │─────▶│    events   │                    │
│  │              │      │              │                    │
│  │ - id         │      │ - event_id   │                    │
│  │ - status     │      │ - task_id    │                    │
│  │ - user_input │      │ - payload    │                    │
│  │ - query      │      │ - created_at │                    │
│  │ - extras     │      └──────────────┘                    │
│  │ - artifact   │                                            │
│  └──────────────┘                                            │
└─────────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────┐
│              Supabase Storage (또는 로컬)                    │
│                                                              │
│  files/outputs/{task_id}/                                   │
│  ├── bpmn/                                                   │
│  │   └── process_*.bpmn                                     │
│  ├── dmn/                                                   │
│  │   └── decisions.dmn                                      │
│  └── skills/                                                │
│      └── *.skill.md                                          │
└─────────────────────────────────────────────────────────────┘
```

---

## 데이터 흐름

### 1. 작업 폴링 단계

```
ProcessGPTAgentServer
    │
    ├─▶ Supabase todolist 테이블 조회
    │   WHERE agent_type = 'pdf2bpmn'
    │   AND status = 'pending'
    │
    └─▶ 작업 발견 시 PDF2BPMNExecutor.execute() 호출
```

**폴링 조건:**
- `agent_type = 'pdf2bpmn'`
- `status = 'pending'`
- 폴링 간격: 5초 (기본값)

### 2. 컨텍스트 추출 단계

```
RequestContext
    │
    ├─▶ context.get_context_data()
    │   │
    │   ├─▶ row: todolist 테이블 레코드
    │   │   - id (task_id)
    │   │   - proc_inst_id
    │   │   - root_proc_inst_id
    │   │   - tenant_id
    │   │   - user_input
    │   │   - query
    │   │   - status
    │   │
    │   └─▶ extras: JSONB 컬럼
    │       - form_id
    │       - form_fields
    │
    └─▶ _extract_context_data()로 필요한 데이터 추출
```

### 3. 파일 경로 추출 단계

```
입력 소스 (우선순위 순)
    │
    ├─▶ [1순위] user_input
    │   └─▶ JSON 파싱 → pdf_path 또는 pdf_paths 추출
    │
    ├─▶ [2순위] query
    │   └─▶ JSON 추출 → 재귀 탐색 → attachment.fullPath 등
    │
    └─▶ [3순위] form_fields (현재 사용 안 함)
        └─▶ 재귀 탐색 → 파일 경로 찾기

파일 경로 처리
    │
    ├─▶ Supabase Storage URL인 경우
    │   └─▶ _download_from_storage() → 로컬 다운로드
    │
    └─▶ 로컬 경로인 경우
        └─▶ 파일 존재 확인
```

### 4. 워크플로우 실행 단계

```
PDF2BPMNWorkflow 실행 (비동기)
    │
    ├─▶ [1] ingest_pdf: PDF 파싱
    ├─▶ [2] segment_sections: 섹션 분석 및 임베딩
    ├─▶ [3] extract_candidates: 엔티티 추출
    ├─▶ [4] normalize_entities: 정규화 및 중복 제거
    ├─▶ [5] generate_skills: Agent Skill 문서 생성
    ├─▶ [6] generate_dmn: DMN 생성
    ├─▶ [7] assemble_bpmn: BPMN 생성
    └─▶ [8] export_artifacts: 결과 저장 (워크플로우 내부)

각 단계마다 이벤트 전송
    ├─▶ task_working (시작)
    └─▶ task_working (완료)
```

### 5. 결과 저장 단계

```
_save_final_artifacts()
    │
    ├─▶ 로컬 임시 저장
    │   └─▶ output/{task_id}/bpmn/*.bpmn
    │       output/{task_id}/dmn/decisions.dmn
    │       output/{task_id}/skills/*.skill.md
    │
    ├─▶ Supabase Storage 업로드 (설정된 경우)
    │   └─▶ files/outputs/{task_id}/bpmn/*.bpmn
    │       files/outputs/{task_id}/dmn/decisions.dmn
    │       files/outputs/{task_id}/skills/*.skill.md
    │
    └─▶ Storage URL 반환
```

### 6. 이벤트 전송 단계

```
이벤트 전송
    │
    ├─▶ TaskStatusUpdateEvent
    │   ├─▶ task_started
    │   ├─▶ task_working (각 단계별)
    │   ├─▶ task_completed
    │   └─▶ task_error (오류 시)
    │
    └─▶ TaskArtifactUpdateEvent
        └─▶ bpmn_result (최종 결과)
            └─▶ todolist.artifact 컬럼에 저장
```

---

## 입력 데이터 구조

### todolist 테이블 스키마

```sql
CREATE TABLE todolist (
    id UUID PRIMARY KEY,                    -- task_id
    proc_inst_id UUID,                      -- 프로세스 인스턴스 ID
    root_proc_inst_id UUID,                 -- 루트 프로세스 인스턴스 ID
    tenant_id TEXT,                         -- 테넌트 ID
    agent_type TEXT,                        -- 'pdf2bpmn'
    status TEXT,                            -- 'pending', 'processing', 'completed', 'failed'
    user_input TEXT,                        -- 사용자 입력 (JSON 또는 문자열)
    query TEXT,                             -- 쿼리 데이터 (JSON 또는 마크다운+JSON)
    extras JSONB,                           -- 추가 데이터
    artifact TEXT,                          -- 최종 결과물 (JSON)
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
```

### extras JSONB 구조

```json
{
  "form_id": "form_123",
  "form_fields": {
    "user_data_extraction_review_process_request_extraction_activity_form": {
      "attachment": {
        "name": "content (1).pdf",
        "path": "uploads/1767247598412_content__1_.pdf",
        "fullPath": "http://127.0.0.1:54321/storage/v1/object/public/files/uploads/1767247598412_content__1_.pdf"
      }
    }
  }
}
```

### user_input 형태

**형태 1: JSON 객체**
```json
{
  "pdf_path": "C:\\Users\\...\\file.pdf"
}
```

**형태 2: JSON 배열**
```json
{
  "pdf_paths": [
    "path1.pdf",
    "path2.pdf"
  ]
}
```

**형태 3: 문자열 (직접 경로)**
```
C:\Users\...\file.pdf
```

### query 형태

**형태 1: 마크다운 + JSON**
```
[InputData]
{
  "user_data_extraction_review_process_request_extraction_activity_form": {
    "attachment": {
      "fullPath": "http://127.0.0.1:54321/storage/v1/object/public/files/uploads/xxx.pdf"
    }
  }
}
```

**형태 2: 순수 JSON**
```json
{
  "attachment": {
    "fullPath": "http://..."
  }
}
```

### 파일 경로 추출 우선순위

1. **user_input** (최우선)
   - JSON 파싱 시도
   - `pdf_path` 또는 `pdf_paths` 키 확인
   - 실패 시 문자열로 처리

2. **query** (차순위)
   - `{`로 시작하는 JSON 추출
   - 재귀적으로 `fullPath`, `url`, `path` 등 키 탐색

3. **form_fields** (현재 사용 안 함)
   - 재귀적으로 파일 경로 탐색

---

## 출력 데이터 구조

### artifact JSON 구조

```json
{
  "bpmn_result": {
    "task_id": "6d0124d0-f6ee-4695-9e9c-419809265e6e",
    "output_base": "outputs/6d0124d0-f6ee-4695-9e9c-419809265e6e",
    "storage_type": "supabase",
    "processes": [
      {
        "process_id": "d43650b8-a156-45cd-92f8-48608fc7a332",
        "name": "요청 관리 절차서",
        "bpmn_file": "https://...supabase.co/storage/v1/object/public/files/outputs/.../bpmn/process__d43650b8.bpmn",
        "bpmn_file_name": "process_요청_관리_절차서_d43650b8.bpmn",
        "bpmn_storage_path": "outputs/.../bpmn/process__d43650b8.bpmn",
        "statistics": {
          "tasks": 5,
          "roles": 3
        }
      }
    ],
    "dmn": {
      "file": "https://...supabase.co/storage/v1/object/public/files/outputs/.../dmn/decisions.dmn",
      "file_name": "decisions.dmn",
      "storage_path": "outputs/.../dmn/decisions.dmn"
    },
    "skills": {
      "skill_123": {
        "file": "https://...supabase.co/storage/v1/object/public/files/outputs/.../skills/skill_123.skill.md",
        "file_name": "skill_123.skill.md",
        "storage_path": "outputs/.../skills/skill_123.skill.md"
      }
    }
  },
  "metadata": {
    "task_id": "6d0124d0-f6ee-4695-9e9c-419809265e6e",
    "proc_inst_id": "user_data_extraction_review_process.9a5f7bf7-3289-47e9-8f54-b0b14febc0f7",
    "completed_at": "2026-01-01T16:58:59.071501",
    "statistics": {
      "processes": 8,
      "tasks": 30,
      "roles": 1,
      "gateways": 5,
      "decisions": 1
    }
  }
}
```

### Storage 저장 구조

```
Supabase Storage: files/outputs/{task_id}/
├── bpmn/
│   ├── process_{sanitized_name}_{proc_id}.bpmn
│   └── process_{sanitized_name2}_{proc_id2}.bpmn
├── dmn/
│   └── decisions.dmn
└── skills/
    ├── {skill_id1}.skill.md
    └── {skill_id2}.skill.md
```

**파일명 변환 규칙:**
- 한글 및 특수문자 → 언더스코어(`_`)로 변환
- 영문/숫자/언더스코어/하이픈만 유지
- 연속된 언더스코어는 하나로 통합

---

## 확장 가능한 구조

### 1. 다른 테이블에서 데이터 받기

현재는 `todolist` 테이블에서만 데이터를 받지만, 다른 테이블에서도 받을 수 있도록 확장 가능합니다.

#### 방법 1: ProcessGPTAgentServer 설정 변경

```python
# server.py 수정
server = ProcessGPTAgentServer(
    agent_executor=executor,
    agent_type="pdf2bpmn",
    # 다른 테이블 지정 가능 (SDK 지원 시)
    table_name="custom_tasks"  # 예시
)
```

#### 방법 2: 커스텀 폴링 로직 구현

```python
# executor.py에 커스텀 메서드 추가
async def fetch_tasks_from_custom_table(self):
    """커스텀 테이블에서 작업 가져오기"""
    # 직접 Supabase 클라이언트로 조회
    result = self._supabase_client.table("custom_tasks").select("*").eq("status", "pending").execute()
    return result.data
```

### 2. 다른 데이터 소스에서 파일 경로 받기

현재는 `user_input`, `query`, `form_fields`에서만 파일 경로를 추출하지만, 다른 필드도 지원 가능합니다.

#### 확장 방법

```python
# executor.py의 _extract_pdf_paths_from_input() 수정
def _extract_pdf_paths_from_input(
    self,
    user_input: str,
    query: str,
    form_fields: Optional[Dict[str, Any]] = None,
    custom_field: Optional[str] = None,  # 새로운 필드 추가
    task_id: Optional[str] = None
) -> List[str]:
    # 기존 로직...
    
    # 새로운 필드 처리 추가
    if not pdf_paths and custom_field:
        # 커스텀 필드에서 파일 경로 추출
        pdf_paths.extend(self._extract_from_custom_field(custom_field))
    
    return validated_paths
```

### 3. 다른 Storage에 저장하기

현재는 Supabase Storage만 지원하지만, 다른 Storage도 지원 가능합니다.

#### 확장 방법

```python
# executor.py에 Storage 인터페이스 추가
class StorageAdapter(ABC):
    @abstractmethod
    def upload(self, local_path: str, storage_path: str) -> str:
        """파일 업로드 및 URL 반환"""
        pass

class SupabaseStorageAdapter(StorageAdapter):
    # 현재 구현

class S3StorageAdapter(StorageAdapter):
    # AWS S3 구현

class AzureStorageAdapter(StorageAdapter):
    # Azure Blob Storage 구현

# executor.py에서 사용
def __init__(self):
    # ...
    if Config.STORAGE_TYPE == "supabase":
        self._storage = SupabaseStorageAdapter()
    elif Config.STORAGE_TYPE == "s3":
        self._storage = S3StorageAdapter()
    # ...
```

### 4. 다른 출력 형식 지원

현재는 BPMN, DMN, Skill만 생성하지만, 다른 형식도 추가 가능합니다.

#### 확장 방법

```python
# _save_final_artifacts()에 추가
async def _save_final_artifacts(self, state: dict, task_id: str, proc_inst_id: str):
    # 기존 BPMN, DMN, Skill 저장...
    
    # 새로운 형식 추가
    if state.get("yaml_output"):
        yaml_dir = task_output_dir / "yaml"
        # YAML 파일 저장 및 업로드
```

### 5. 이벤트 전송 대상 변경

현재는 `events` 테이블에만 저장하지만, 다른 대상에도 전송 가능합니다.

#### 확장 방법

```python
# _create_and_enqueue_event() 수정
def _create_and_enqueue_event(self, ...):
    # 기존 이벤트 큐에 추가
    event_queue.enqueue_event(event)
    
    # 커스텀 이벤트 핸들러 호출
    if self._custom_event_handlers:
        for handler in self._custom_event_handlers:
            handler(event)
```

---

## 주요 메서드 설명

### PDF2BPMNExecutor 클래스

#### `__init__()`
- Executor 초기화
- PDF2BPMNWorkflow 인스턴스 생성
- Supabase 클라이언트 초기화 (선택적)

#### `execute(context, event_queue)`
- **메인 실행 메서드**
- 컨텍스트에서 데이터 추출
- 파일 경로 추출 및 다운로드
- 워크플로우 실행
- 결과 저장 및 이벤트 전송

#### `_extract_context_data(context)`
- RequestContext에서 필요한 데이터 추출
- `todolist` 레코드와 `extras`에서 정보 추출

#### `_extract_pdf_paths_from_input(user_input, query, form_fields)`
- 파일 경로 추출 (우선순위: user_input > query > form_fields)
- Supabase Storage URL 자동 다운로드
- 로컬 경로 검증

#### `_save_final_artifacts(state, task_id, proc_inst_id)`
- 최종 결과물 저장
- 로컬 임시 저장
- Supabase Storage 업로드 (설정된 경우)
- Storage URL 반환

#### `_upload_to_storage(local_file_path, storage_path)`
- Supabase Storage에 파일 업로드
- Public URL 반환

#### `_sanitize_storage_path(path)`
- Storage 경로를 URL-safe하게 변환
- 한글 및 특수문자 제거

---

## 환경 변수 설정

### 필수 환경 변수

```env
# Supabase
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_ANON_KEY=your_anon_key
# 또는
SERVICE_ROLE_KEY=your_service_role_key

SUPABASE_STORAGE_BUCKET=files

# OpenAI
OPENAI_API_KEY=your_api_key
OPENAI_MODEL=gpt-4o

# Neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your_password
```

---

## 실행 방법

### 서버 시작

```bash
# 방법 1: run.py 사용
python run.py agent

# 방법 2: 직접 실행
python -m src.pdf2bpmn.agent.server
```

### 작업 생성 (Supabase)

```sql
INSERT INTO todolist (
    id,
    proc_inst_id,
    root_proc_inst_id,
    tenant_id,
    agent_type,
    status,
    user_input,
    query,
    created_at,
    updated_at
) VALUES (
    gen_random_uuid()::text,
    gen_random_uuid()::text,
    gen_random_uuid()::text,
    'default',
    'pdf2bpmn',
    'pending',
    '{"pdf_path": "C:\\path\\to\\file.pdf"}'::text,
    NULL,
    NOW(),
    NOW()
);
```

---

## 데이터 흐름 다이어그램

```
[사용자/시스템]
    │
    ├─▶ todolist 테이블에 작업 생성
    │   └─▶ status='pending', agent_type='pdf2bpmn'
    │
    ▼
[ProcessGPTAgentServer]
    │
    ├─▶ 5초마다 todolist 폴링
    │   └─▶ pending 작업 발견
    │
    ▼
[PDF2BPMNExecutor.execute()]
    │
    ├─▶ 컨텍스트 추출
    │   └─▶ user_input, query, form_fields
    │
    ├─▶ 파일 경로 추출
    │   ├─▶ Storage URL → 다운로드
    │   └─▶ 로컬 경로 → 검증
    │
    ├─▶ 워크플로우 실행 (8단계)
    │   ├─▶ 각 단계마다 이벤트 전송
    │   └─▶ events 테이블에 저장
    │
    ├─▶ 결과 저장
    │   ├─▶ 로컬: output/{task_id}/
    │   └─▶ Storage: files/outputs/{task_id}/
    │
    └─▶ artifact 저장
        └─▶ todolist.artifact 컬럼에 JSON 저장
            └─▶ Storage URL 포함
```

---

## 확장 포인트 요약

| 확장 영역 | 현재 구현 | 확장 방법 |
|----------|----------|----------|
| **데이터 소스** | todolist 테이블 | 다른 테이블 또는 API 추가 |
| **파일 경로 추출** | user_input, query, form_fields | 새로운 필드 추가 |
| **Storage** | Supabase Storage | S3, Azure Blob 등 추가 |
| **출력 형식** | BPMN, DMN, Skill | YAML, JSON 등 추가 |
| **이벤트 전송** | events 테이블 | 웹훅, 메시지 큐 등 추가 |

---

## 참고 사항

1. **파일명 변환**: 한글 파일명은 Storage 업로드 시 자동으로 영문으로 변환됩니다.
2. **에러 처리**: 각 단계에서 오류 발생 시 `task_error` 이벤트를 전송하고 로컬 경로로 폴백합니다.
3. **비동기 처리**: 워크플로우는 `ThreadPoolExecutor`를 통해 비동기로 실행됩니다.
4. **취소 지원**: `cancel()` 메서드로 언제든지 작업을 취소할 수 있습니다.

---

## 변경 이력

- 2026-01-01: 초기 문서 작성
  - Supabase Storage 지원 추가
  - 파일 경로 추출 로직 개선
  - 한글 파일명 처리 추가

