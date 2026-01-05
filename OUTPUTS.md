# PDF2BPMN 시스템 출력 항목 정리

이 문서는 PDF2BPMN 시스템에서 생성되는 모든 출력(Output) 항목을 정리한 것입니다.

## 1. 파일 출력 (File System Outputs)

모든 파일은 `Config.OUTPUT_DIR` (기본값: `output/`) 디렉토리에 저장됩니다.

### 1.1 BPMN 파일들

- **`process.bpmn`** (기본/호환성용)
  - 첫 번째 프로세스의 BPMN XML
  - 경로: `output/process.bpmn`
  
- **`process_{safe_name}_{proc_id}.bpmn`** (프로세스별)
  - 각 프로세스마다 생성되는 개별 BPMN 파일
  - `{safe_name}`: 프로세스 이름에서 안전한 파일명으로 변환 (최대 40자)
  - `{proc_id}`: 프로세스 UUID
  - 예시: `process_신규_고객_등록_a1b2c3d4.bpmn`
  - 경로: `output/process_{safe_name}_{proc_id}.bpmn`

### 1.2 DMN 파일들

- **`decisions.dmn`**
  - DMN 의사결정 테이블 XML 파일
  - 경로: `output/decisions.dmn`
  - 형식: DMN 1.3 XML

- **`decisions.json`**
  - DMN 의사결정 테이블 JSON 파일
  - 경로: `output/decisions.json`
  - 형식: JSON

### 1.3 Skill 문서들 (Agent Skill Markdown)

- **`{task_name}.skill.md`**
  - 각 Agent 타입 태스크마다 생성되는 스킬 문서
  - `{task_name}`: 태스크 이름을 파일명 안전하게 변환
  - 경로: `output/{task_name}.skill.md`
  - 형식: Markdown
  - 예시: `주문_처리.skill.md`, `결제_승인.skill.md`

## 2. Neo4j 데이터베이스 저장 항목

모든 엔티티와 관계가 Neo4j에 저장됩니다.

### 2.1 노드 (Nodes)

#### 문서 구조 (Document Structure)
- **Document**: PDF 문서 정보
  - `doc_id`, `file_path`, `file_name`, `page_count`, `created_at`
  
- **Section**: 문서 섹션
  - `section_id`, `doc_id`, `heading`, `level`, `page_from`, `page_to`, `content`
  
- **ReferenceChunk**: 임베딩용 청크
  - `chunk_id`, `doc_id`, `page`, `text`, `embedding` (벡터)

#### 비즈니스 엔티티 (Business Entities)
- **Process**: 프로세스
  - `proc_id`, `name`, `description`, `created_at`
  
- **Task**: 태스크/작업
  - `task_id`, `name`, `description`, `task_type` (AGENT/MANUAL/AUTOMATED), `created_at`
  
- **Role**: 역할
  - `role_id`, `name`, `description`, `created_at`
  
- **Gateway**: 게이트웨이 (분기/병합)
  - `gateway_id`, `name`, `gateway_type`, `created_at`
  
- **Event**: 이벤트 (시작/종료)
  - `event_id`, `name`, `event_type`, `created_at`

#### 생성 아티팩트 (Generated Artifacts)
- **Skill**: Agent 스킬
  - `skill_id`, `name`, `description`, `md_path`, `outputs`, `created_at`
  
- **DMNDecision**: DMN 의사결정
  - `decision_id`, `name`, `description`, `input_data`, `output_data`, `created_at`
  
- **DMNRule**: DMN 규칙
  - `rule_id`, `decision_id`, `conditions`, `outputs`, `created_at`

#### 추적 정보 (Tracking)
- **Evidence**: 근거/증거
  - `evidence_id`, `entity_type`, `entity_id`, `chunk_id`, `confidence`, `created_at`
  
- **Ambiguity**: 모호성/확인 필요 항목 (HITL용)
  - `ambiguity_id`, `question`, `status`, `entity_type`, `entity_id`, `created_at`

### 2.2 관계 (Relationships)

- **HAS_SECTION**: Document → Section
- **HAS_CHUNK**: Document → ReferenceChunk
- **HAS_TASK**: Process → Task
- **PERFORMED_BY**: Task → Role
- **NEXT**: Task → Task (순서/시퀀스 플로우)
- **HAS_GATEWAY**: Process → Gateway
- **HAS_EVENT**: Process → Event
- **HAS_SKILL**: Role → Skill
- **LINKED_TO_SKILL**: Task → Skill
- **MAKES_DECISION**: Role → DMNDecision
- **HAS_RULE**: DMNDecision → DMNRule
- **SUPPORTED_BY**: Entity → ReferenceChunk (증거 링크)
- **HAS_OUTPUT**: Task → DMNDecision (태스크의 출력이 의사결정)

## 3. API 응답 (API Response)

### 3.1 Job Result (`/api/process/{job_id}` 응답)

```json
{
  "job_id": "uuid",
  "status": "completed|processing|error|pending",
  "progress": 0-100,
  "current_step": "step_name",
  "detail_message": "상세 메시지",
  "chunk_info": {
    "current": 1,
    "total": 205
  },
  "result": {
    "processes": 3,  // 프로세스 개수
    "tasks": 45,     // 태스크 개수
    "roles": 12,     // 역할 개수
    "decisions": 5,  // DMN 의사결정 개수
    "bpmn_path": "output/process.bpmn",  // 기본 BPMN 경로 (호환성)
    "bpmn_paths": [  // 모든 BPMN 파일 경로 리스트
      "output/process.bpmn",
      "output/process_프로세스1_uuid.bpmn",
      "output/process_프로세스2_uuid.bpmn"
    ],
    "bpmn_files": {  // process_id -> file_path 매핑
      "proc-uuid-1": "output/process_프로세스1_uuid.bpmn",
      "proc-uuid-2": "output/process_프로세스2_uuid.bpmn"
    },
    "dmn_path": "output/decisions.dmn"
  },
  "steps": [
    {
      "name": "ingest_pdf",
      "label": "PDF 파싱",
      "status": "completed"
    },
    // ...
  ]
}
```

### 3.2 엔티티 조회 API 응답

- **`/api/processes`**: 프로세스 리스트
- **`/api/processes/{process_id}`**: 프로세스 상세 (BPMN 포함)
- **`/api/tasks`**: 태스크 리스트
- **`/api/roles`**: 역할 리스트
- **`/api/skills`**: 스킬 리스트
- **`/api/decisions`**: DMN 의사결정 리스트

각 응답은 해당 엔티티의 Pydantic 모델 직렬화 결과입니다.

## 4. Workflow State 객체 (GraphState)

Workflow 실행 중 내부적으로 사용되는 State 객체에 포함된 모든 데이터:

### 4.1 입력
- `pdf_paths`: list[str] - 처리할 PDF 파일 경로들

### 4.2 문서 구조
- `documents`: list[Document] - 문서 정보
- `sections`: list[Section] - 섹션 리스트
- `reference_chunks`: list[ReferenceChunk] - 임베딩용 청크들

### 4.3 추출된 엔티티
- `processes`: list[Process] - 프로세스 리스트
- `tasks`: list[Task] - 태스크 리스트
- `roles`: list[Role] - 역할 리스트
- `gateways`: list[Gateway] - 게이트웨이 리스트
- `events`: list[Event] - 이벤트 리스트

### 4.4 생성된 아티팩트
- `skills`: list[Skill] - 스킬 리스트
- `dmn_decisions`: list[DMNDecision] - DMN 의사결정 리스트
- `dmn_rules`: list[DMNRule] - DMN 규칙 리스트

### 4.5 추적 정보
- `evidences`: list[Evidence] - 증거 리스트
- `open_questions`: list[Ambiguity] - 미해결 질문들 (HITL)
- `resolved_questions`: list[Ambiguity] - 해결된 질문들

### 4.6 출력 데이터
- `bpmn_xml`: str | None - 메인 BPMN XML (첫 번째 프로세스, 호환성용)
- `bpmn_xmls`: dict[str, str] - process_id -> bpmn_xml 매핑 (모든 프로세스)
- `bpmn_files`: dict[str, str] - process_id -> file_path 매핑
- `skill_docs`: dict[str, str] - task_id -> markdown_content 매핑
- `dmn_xml`: str | None - DMN XML 문자열

### 4.7 제어 정보
- `current_step`: str - 현재 워크플로우 단계
- `confidence_threshold`: float - 신뢰도 임계값 (기본 0.8)
- `error`: str | None - 에러 메시지
- `current_question`: Ambiguity | None - 현재 HITL 질문
- `user_answer`: str | None - 사용자 답변

## 5. 출력 파일 접근 방법

### 5.1 파일 다운로드 API

- **`/api/download/bpmn/{process_id}`**: 특정 프로세스 BPMN 다운로드
- **`/api/download/dmn`**: DMN 파일 다운로드
- **`/api/download/skill/{skill_id}`**: 스킬 문서 다운로드

### 5.2 직접 파일 경로 접근

모든 파일은 `output/` 디렉토리에 저장되므로 직접 접근 가능합니다.

## 6. 데이터 흐름 요약

```
PDF 파일 업로드
    ↓
[1] PDF 파싱 → Document, Section, Chunk 생성
    ↓
[2] 엔티티 추출 → Process, Task, Role, Gateway, Event 추출
    ↓
[3] 정규화 → 중복 제거, 병합
    ↓
[4] 관계 생성 → Neo4j에 관계 저장
    ↓
[5] Skill 생성 → Agent 태스크 → .skill.md 파일 생성
    ↓
[6] DMN 생성 → DMNDecision, DMNRule → decisions.dmn, decisions.json 생성
    ↓
[7] BPMN 생성 → 각 프로세스별 .bpmn 파일 생성
    ↓
[8] 완료 → 모든 파일과 Neo4j 데이터 준비 완료
```

## 7. 참고 사항

- **파일 경로**: 모든 파일은 `Config.OUTPUT_DIR` (기본: `output/`) 디렉토리에 저장
- **BPMN 파일**: 프로세스마다 개별 파일 생성 + 기본 `process.bpmn` (호환성)
- **Skill 파일**: Agent 타입 태스크만 생성 (TaskType.AGENT)
- **DMN 파일**: 의사결정이 있을 때만 생성
- **Neo4j**: 모든 엔티티와 관계가 영구 저장되며, API를 통해 조회 가능
- **State 객체**: 워크플로우 실행 중 메모리에만 존재 (완료 후 일부는 파일/DB로 저장)







