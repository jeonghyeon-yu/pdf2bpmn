"""LLM-based entity extraction from text."""
import json
from typing import Any

from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field

from ..config import Config
from ..models.entities import (
    Process, Task, Role, Gateway, Event,
    DMNDecision, DMNRule, TaskType, GatewayType, EventType,
    generate_id
)


class ExtractedEntities(BaseModel):
    """Extracted entities from text."""
    processes: list[dict] = Field(default_factory=list)
    tasks: list[dict] = Field(default_factory=list)
    roles: list[dict] = Field(default_factory=list)
    gateways: list[dict] = Field(default_factory=list)
    events: list[dict] = Field(default_factory=list)
    decisions: list[dict] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    # Relationships
    task_role_mappings: list[dict] = Field(default_factory=list)
    task_process_mappings: list[dict] = Field(default_factory=list)
    # Sequence flows between tasks
    sequence_flows: list[dict] = Field(default_factory=list)


EXTRACTION_PROMPT = """You are an expert at extracting business process elements from Korean business documents.
Your goal is to extract ALL relevant process elements from ANY type of business document, regardless of format or structure.

{existing_context}
{section_context}

**GENERAL EXTRACTION GUIDELINES (일반 추출 가이드라인):**
- Work with documents of ANY format: formal procedures, informal descriptions, tables, lists, narrative text, etc.
- Extract entities even from brief or abstract descriptions
- If text is unclear, make reasonable inferences based on context and naming patterns
- Prioritize completeness over precision - it's better to extract something than nothing

Analyze the following text and extract:
1. **Processes**: Business processes or procedures (절차, 업무 흐름, 처리 단계, 프로세스)
   **CRITICAL RULE: Extract EXACTLY ONE process per section/SOP.**
   - **SOP별 추출 규칙**: 하나의 SOP(표준작업절차서)는 하나의 프로세스를 나타냅니다.
   - If a section heading is provided, use it as the process name (or a refined version of it).
   - If the section heading contains "(Part X)", remove it and use the base SOP title as the process name.
   - If no section heading, identify the single main process described in this text.
   - DO NOT extract multiple processes from a single section - all tasks/activities belong to ONE process.
   - DO NOT create separate processes for different parts of the same SOP - they are all part of ONE process.
   - If the text describes sub-steps or detailed procedures, they are TASKS within the main process, NOT separate processes.
   
   **MEGA/MAJOR 프로세스 분류 (프로세스 계층 구조):**
   - **중요**: 한 PDF 문서의 모든 프로세스는 같은 Mega Process에 속합니다.
   - **Mega Process (최상단 분류)**: PDF 문서 전체를 묶는 최상단 카테고리 (한글)
     * PDF 문서 전체 내용을 요약하여 문서의 주요 주제나 영역을 파악
     * 예시: "운영 관리", "IT 서비스 관리", "구매 관리", "인사 관리", "재무 관리"
     * 한 PDF 문서의 모든 SOP(절차서)는 이 Mega Process 하위에 속함
     * 문서 전체 내용을 분석하여 가장 적절한 상위 분류를 설정
   - **Major Process (중간 분류)**: Mega Process 하위의 세부 카테고리 (한글)
     * **중요**: 문서 구조에서 명확하게 파악 가능한 중간 분류를 추출해야 함
     * 문서 내 챕터, 대제목, 중간 섹션 제목, 목차 구조에서 파악
     * 예시: "인시던트 관리", "변경 관리", "용역 관리", "요청 관리", "매입 관리"
     * "제N장", "제N절", "Part N", "Chapter N" 같은 구조적 구분에서 추출
     * 섹션 제목이나 챕터 제목이 Major Process가 될 수 있음
     * **반드시 문서 구조를 분석하여 Major Process를 추출하려고 노력하세요**
     * 명확하지 않은 경우에만 null로 설정 (Mega Process 바로 하위에 SOP가 위치)
   - **추출 규칙:**
     * **한 PDF의 모든 프로세스는 같은 mega_process_id를 가져야 함**
     * 문서 전체 내용을 요약하여 문서의 주요 주제를 mega_process_id로 설정
     * major_process_id는 문서 구조(목차, 챕터, 섹션)를 분석하여 추출
     * "제1장 요청 관리", "제2장 변경 관리" 같은 구조에서 "요청 관리", "변경 관리"를 major_process_id로 추출
     * 섹션 제목이나 중간 제목이 Major Process가 될 수 있음
2. **Tasks/Activities**: Individual activities or actions (행위: ~한다, ~해야 한다, 점검, 승인, 검토, 접수, 등록, 통보, 보고)
   **MANDATORY TASK EXTRACTION (필수 태스크 추출):**
   - **You MUST extract at least one task from this section, even if the text is brief or abstract.**
   - **If you cannot find explicit tasks, extract activities from the process name or section heading.**
   - **DO NOT return an empty tasks array under any circumstances.**
   - **Examples of mandatory extraction:**
     * "요청 관리 절차서" → MUST extract tasks like: "요청 접수", "요청 검토", "요청 처리", "요청 완료" etc.
     * "서비스 수준 관리 절차서" → MUST extract: "서비스 수준 관리" or "서비스 수준 관리 활동 수행"
     * Even if text only says "요청을 관리한다", extract: "요청 관리" as a task
     * If text describes a process but no explicit tasks, infer at least 2-3 tasks from the process name and context
   - **If text is very brief or abstract**: Extract at least ONE main activity from the process name or section heading
     * Example: "서비스 수준 관리 절차서" → task: "서비스 수준 관리" or "서비스 수준 관리 활동 수행"
     * Example: "요청관리 프로세스" → task: "요청 관리" or "요청 처리"
   - **Look for action verbs**: 한다, 수행한다, 처리한다, 검토한다, 승인한다, 작성한다, 제출한다, 등록한다, 통보한다, 보고한다, 확인한다, 관리한다, 운영한다, 점검한다, 등
   - **Look for numbered steps**: 1단계, 2단계, Step 1, Step 2, 첫째, 둘째, ①, ②, (1), (2)
   - **Look for procedural phrases**: 다음 단계, 이후, 완료 후, 다음으로, 그 다음, 이어서
   - **Look for imperative forms**: ~하라, ~해야 한다, ~필요하다, ~요구된다
   - **Look for process descriptions**: Even if text describes "what should be done" rather than "how", extract the main activity
   - **General patterns to extract as tasks**:
     * Process name + "수행", "관리", "처리", "운영" → Extract as task
     * "~를 한다", "~을 수행한다" → Extract as task
     * Section headings that describe activities → Extract as task
   - Each task MUST have a parent_process field set to the process name extracted from this section
3. **Roles**: Actors or performers (담당자, 승인권자, 검토자, 부서명, 직책, 시스템, 외부기관)
   - Extract roles even if not explicitly stated - infer from context (e.g., "운영자", "관리자", "담당자")
   - Look for role indicators: ~자가, ~담당, ~부서, ~팀, ~기관, ~시스템
   - Common roles: 운영자, 관리자, 담당자, 승인권자, 검토자, 요청자, 처리자
4. **Gateways**: Decision/branching POINTS only (분기점 - where flow splits or merges)
   - Extract gateways when you see conditional logic: "~인 경우", "~면", "~시", "아니면", "그렇지 않으면"
   - Even if not explicitly stated, infer gateways from conditional flows
   - Look for decision points: "판단", "확인", "검토", "여부", "기준"
5. **Events**: Start/End triggers (요청 접수 시, 신청서 제출 후, 정기적으로, 완료 시)
   - Extract start events: "시작", "요청 시", "발생 시", "접수 시", "제출 시"
   - Extract end events: "완료", "종료", "완료 시", "종료 시", "마무리"
   - Look for temporal triggers: "정기적으로", "주기적으로", "매월", "매주"
6. **Decisions**: Business rules or decision logic (if-then rules)
   - Extract decision points and their logic
   - Look for business rules: "규칙", "기준", "조건", "판단"
7. **Rules**: Specific decision rules (조건-결과 pairs)
   - Extract if-then patterns: "만약 ~이면", "~인 경우", "~시", "~하면"
   - Extract decision tables or rule sets

IMPORTANT: Also extract RELATIONSHIPS between entities:
8. **task_role_mappings**: Which role performs which task
9. **task_process_mappings**: Which process contains which task
10. **sequence_flows**: The order/sequence between tasks WITH CONDITIONS (VERY IMPORTANT!)
    - Identify which task comes BEFORE and AFTER another
    - **CONDITIONS GO HERE, NOT IN GATEWAYS**: "승인인 경우", "거부인 경우", "예산 부족 시", "금액 100만원 이상" etc.
    - Look for conditional keywords: "~인 경우", "~면", "~시", "아니면", "그렇지 않으면"
    - Look for sequential keywords: "다음", "이후", "후에", "그 다음", "완료 후"
    - Look for numbered steps: 1단계, 2단계, Step 1, Step 2

For each entity, provide:
- name: Clear, concise name
- description: Brief description from the text
- evidence: The exact text span that supports this extraction
- confidence: Your confidence level (0.0 to 1.0)
- order: Sequential order number if identifiable (1, 2, 3...)

For processes, also identify:
- process_id: 프로세스 식별자 (snake_case 형식의 영어 ID, proc_def 테이블의 id 필드로 사용됨)
  * 예시: "구성 관리 절차서" → "configuration_management_procedure"
  * 예시: "요청 관리 절차서" → "request_management_procedure"
  * 프로세스 이름을 영어로 번역한 후 snake_case 형식으로 변환
  * 소문자, 언더스코어(_) 사용, 특수문자 제거
- mega_process_id: Mega Process 이름 (최상단 분류, PDF 전체를 묶는 카테고리, 한글)
  * 한 PDF 문서의 모든 프로세스는 같은 mega_process_id를 가져야 함
  * 문서 제목이나 문서의 주요 주제를 기반으로 설정
  * 예시: "운영 관리", "IT 서비스 관리", "구매 관리"
- major_process_id: Major Process 이름 (중간 분류, Mega Process 하위의 세부 카테고리, 한글)
  * 문서 내 챕터, 대제목, 중간 섹션 제목에서 파악
  * 예시: "인시던트 관리", "변경 관리", "용역 관리"
  * 명확하지 않은 경우 null로 설정
- name: 프로세스 이름 (실제 SOP/절차서 이름)
- description: 프로세스 설명
- evidence: 근거 텍스트
- confidence: 신뢰도

For tasks, also identify:
- task_type: "human" (사람이 수행), "agent" (AI/자동화 가능), "system" (시스템 자동)
- performer_role: Name of the role that performs this task (IMPORTANT!)
- parent_process: Name of the process this task belongs to (IMPORTANT!)
- order: Sequential order within the process (1, 2, 3...)
- next_task: Name of the task that follows this one (if identifiable)
- previous_task: Name of the task that precedes this one (if identifiable)

For gateways (IMPORTANT: Gateway is just a BRANCHING POINT, NOT the condition itself):
- gateway_type: "exclusive" (XOR - only one path taken), "parallel" (AND - all paths), "inclusive" (OR)
- name: Descriptive name for the decision point (e.g., "승인 여부 분기", "예산 확인 분기", "금액 기준 분기")
  DO NOT put condition text here - just the name of the decision point
- parent_process: Name of the process this gateway belongs to
- incoming_task: Name of the task before this gateway
- description: Brief description of what decision is being made

For decisions:
- input_data: List of input data items
- output_data: List of output data items
- related_role: Role that makes this decision

For task_role_mappings:
- task_name: Name of the task
- role_name: Name of the role that performs it

For task_process_mappings:
- task_name: Name of the task
- process_name: Name of the parent process

**For sequence_flows (CRITICAL - CONDITIONS ARE EXTRACTED HERE!):**
- from_task: Name of the source task (or gateway name like "승인 여부 분기")
- to_task: Name of the target task
- condition: **THE CONDITION FOR THIS SPECIFIC PATH** (VERY IMPORTANT!)
  Examples:
    - "승인인 경우" (when approved)
    - "거부인 경우" (when rejected)
    - "예산 충분" (budget sufficient)
    - "예산 부족" (budget insufficient)
    - "금액 100만원 이상" (amount >= 1M)
    - "금액 100만원 미만" (amount < 1M)
  Leave empty ("") for default/unconditional flows
- process_name: Name of the process this flow belongs to

Example of correct extraction:
If text says: "승인권자가 승인하면 발주 처리를 진행하고, 거부하면 구매요청자에게 반려 통보한다"
Extract:
- Gateway: name="승인 여부 분기", gateway_type="exclusive"
- sequence_flows:
  1. from_task="승인 여부 분기", to_task="발주 처리", condition="승인인 경우"
  2. from_task="승인 여부 분기", to_task="반려 통보", condition="거부인 경우"

TEXT TO ANALYZE:
{text}

Respond with a JSON object containing arrays for each entity type.
Return ONLY valid JSON, no markdown formatting."""


# Context template for existing processes/roles/tasks
EXISTING_CONTEXT_TEMPLATE = """
**IMPORTANT - EXISTING ENTITIES (이미 추출된 엔티티들):**

{process_list}
{role_list}
{task_list}

**CRITICAL RULES FOR PROCESS IDENTIFICATION (프로세스 식별 규칙):**
1. **ONE PROCESS PER SECTION RULE (섹션당 하나의 프로세스 규칙):**
   - Extract EXACTLY ONE process from each section of text.
   - If a section heading is provided, use it (or a refined version) as the process name.
   - All tasks, gateways, events, and decisions in this section belong to this ONE process.
   - DO NOT extract multiple processes from a single section.

2. If a task clearly belongs to an EXISTING process listed above, use that EXACT process name for parent_process.
   (태스크가 위에 나열된 기존 프로세스에 속하면, 정확히 그 프로세스 이름을 parent_process로 사용하세요)

3. Do NOT create a new process if the content describes steps/tasks of an existing process.
   (내용이 기존 프로세스의 단계/태스크를 설명하는 경우 새 프로세스를 만들지 마세요)

4. "발주 처리", "입고 검수", "대금 지급" etc. are likely TASKS within a larger process, NOT separate processes.
   ("발주 처리", "입고 검수", "대금 지급" 등은 별도 프로세스가 아니라 상위 프로세스의 태스크일 가능성이 높습니다)

5. Look for phrases like "~단계", "~절차", "제N조" which indicate sub-steps of an existing process.
   ("~단계", "~절차", "제N조" 같은 표현은 기존 프로세스의 하위 단계를 나타냅니다)

6. Only create a NEW process if the text explicitly defines a completely different business process.
   (텍스트가 완전히 다른 업무 프로세스를 명시적으로 정의하는 경우에만 새 프로세스를 생성하세요)

7. For existing roles, use the EXACT same name - do not create duplicates with slightly different names.
   (기존 역할의 경우 정확히 같은 이름을 사용하세요 - 약간 다른 이름으로 중복 생성하지 마세요)

**CRITICAL RULES FOR TASK DEDUPLICATION (태스크 중복 제거 규칙):**
7. BEFORE creating a new task, check the EXISTING TASKS list above. 
   - Only skip if the task is EXACTLY the same (same name, same process, same role).
   - If the task is similar but has different details, different order, or is in a different context, CREATE IT.
   - DO NOT skip tasks just because they sound similar - different tasks should be extracted separately.
   - **IMPORTANT**: Extract ALL distinct tasks from the current section, even if they seem similar to existing tasks.

8. **IMPORTANT**: Extract ALL distinct tasks from the current section.
   - Only merge tasks if they are TRULY the same task described differently (e.g., "요청 접수" and "요청 접수" are the same).
   - If tasks are sequential steps or different activities, extract them as SEPARATE tasks.
   - Example: "요청 접수", "요청 검토", "요청 처리" are THREE separate tasks, not one.
   - Example: "구매요청서 접수", "구매요청서 검토", "구매요청서 승인" are THREE separate tasks.
   - DO NOT merge tasks just because they are performed by the same role or are sequential.

9. Tasks are SEPARATE when:
   - They are different activities (even if performed by the same role)
   - They have different names
   - They are described as sequential steps (1단계, 2단계, 첫째, 둘째, etc.)
   - They belong to different parts of the process
   - They have different order numbers
   - They are mentioned as separate actions in the text

10. DO NOT merge tasks unless they are EXACTLY the same activity.
    - If the current text describes a new activity or step, extract it as a NEW task.
    - If the text provides more detail about an existing task, you can still extract it if it represents a distinct step.

"""


class EntityExtractor:
    """Extract business process entities using LLM."""
    
    def __init__(self):
        llm_kwargs = {
            "model": Config.OPENAI_MODEL,
            "api_key": Config.OPENAI_API_KEY,
            "temperature": 0
        }
        if Config.OPENAI_BASE_URL:
            llm_kwargs["base_url"] = Config.OPENAI_BASE_URL
        self.llm = ChatOpenAI(**llm_kwargs)
        self.parser = JsonOutputParser(pydantic_object=ExtractedEntities)
        self.prompt = ChatPromptTemplate.from_template(EXTRACTION_PROMPT)
        self.chain = self.prompt | self.llm | self.parser
    
    def _build_context(
        self, 
        existing_processes: list[str] = None, 
        existing_roles: list[str] = None,
        existing_tasks: list[dict] = None
    ) -> str:
        """기존 프로세스/역할/태스크 목록으로 컨텍스트 문자열 생성
        
        Args:
            existing_processes: 기존 프로세스 이름 목록
            existing_roles: 기존 역할 이름 목록
            existing_tasks: 기존 태스크 목록 [{name, role, process, order}, ...]
        """
        if not existing_processes and not existing_roles and not existing_tasks:
            return ""
        
        process_list = ""
        if existing_processes:
            process_list = "**기존 프로세스 목록 (Existing Processes):**\n" + \
                          "\n".join(f"  - {p}" for p in existing_processes)
        
        role_list = ""
        if existing_roles:
            role_list = "**기존 역할 목록 (Existing Roles):**\n" + \
                       "\n".join(f"  - {r}" for r in existing_roles)
        
        task_list = ""
        if existing_tasks:
            task_entries = []
            for t in existing_tasks:
                entry = f"  - {t.get('name', 'Unknown')}"
                if t.get('role'):
                    entry += f" (담당: {t['role']})"
                if t.get('process'):
                    entry += f" [프로세스: {t['process']}]"
                task_entries.append(entry)
            task_list = "**기존 태스크 목록 (Existing Tasks - DO NOT DUPLICATE):**\n" + \
                       "\n".join(task_entries)
        
        return EXISTING_CONTEXT_TEMPLATE.format(
            process_list=process_list,
            role_list=role_list,
            task_list=task_list
        )
    
    def extract_from_text(
        self, 
        text: str,
        existing_processes: list[str] = None,
        existing_roles: list[str] = None,
        existing_tasks: list[dict] = None,
        section_heading: str = None,
        sop_title: str = None
    ) -> ExtractedEntities:
        """Extract entities from text using LLM.
        
        Args:
            text: 분석할 텍스트
            existing_processes: 이미 추출된 프로세스 이름 목록
            existing_roles: 이미 추출된 역할 이름 목록
            existing_tasks: 이미 추출된 태스크 목록 [{name, role, process, order}, ...]
            section_heading: 섹션 제목 (이것을 프로세스 이름으로 사용)
        
        Returns:
            ExtractedEntities: 추출된 엔티티들
        """
        try:
            # 기존 컨텍스트 생성 (프로세스, 역할, 태스크 모두 포함)
            existing_context = self._build_context(
                existing_processes, 
                existing_roles,
                existing_tasks
            )
            
            # 섹션 컨텍스트 생성
            section_context = ""
            if section_heading or sop_title:
                # sop_title이 있으면 우선 사용 (원본 SOP 제목)
                base_sop_name = sop_title if sop_title else section_heading
                import re
                # "(Part 1)", "(Part 2)" 같은 패턴 제거
                clean_heading = re.sub(r'\s*\(Part\s+\d+\)\s*$', '', base_sop_name).strip() if base_sop_name else ""
                
                section_context = f"""
**SECTION CONTEXT (섹션 컨텍스트):**
- Section Heading: "{section_heading}"
- Original SOP Title: "{sop_title}" (if available)
- **CRITICAL: This section MUST yield at least one task. If the text is brief, infer tasks from the process name or section heading.**
- Base SOP Name: "{clean_heading}"
- **CRITICAL RULE**: This section belongs to SOP "{clean_heading}". 
- **EXTRACT EXACTLY ONE process** from this section. The process name should reflect the SOP name "{clean_heading}".

**MANDATORY TASK EXTRACTION (필수 태스크 추출):**
- **You MUST extract at least one task from this section, even if the text is brief or abstract.**
- If the text is very short or only contains a process name, extract the main activity from the process name itself.
- Examples of extracting tasks from brief text:
  * "서비스 수준 관리 절차서" → Extract task: "서비스 수준 관리" or "서비스 수준 관리 활동"
  * "요청관리 프로세스" → Extract task: "요청 관리" or "요청 처리"
  * "변경관리 절차" → Extract task: "변경 관리" or "변경 처리"
- If the text describes activities, extract each distinct activity as a separate task.
- If the text is procedural, extract each step as a task.
- **DO NOT return an empty tasks array. At minimum, extract one task representing the main activity of this process.**

**IMPORTANT**: 
- If multiple sections share the same base SOP name (e.g., "SOP Name (Part 1)" and "SOP Name (Part 2)"), they all belong to the SAME process and should use the same process name.
- All tasks, gateways, and events in this section belong to this single process. 
- Make sure to set parent_process for all tasks to the process name "{clean_heading}".
"""
            
            result = self.chain.invoke({
                "text": text,
                "existing_context": existing_context,
                "section_context": section_context
            })
            return ExtractedEntities(**result)
        except Exception as e:
            print(f"Extraction error: {e}")
            return ExtractedEntities()
    
    def convert_to_entities(
        self, 
        extracted: ExtractedEntities,
        doc_id: str,
        chunk_id: str = "",
        existing_processes: dict = None,
        existing_roles: dict = None,
        section_heading: str = None,
        sop_title: str = None,
        source_text: str = None
    ) -> dict[str, Any]:
        """Convert extracted data to entity objects with relationships."""
        existing_processes = existing_processes or {}
        existing_roles = existing_roles or {}
        
        entities = {
            "processes": [],
            "tasks": [],
            "roles": [],
            "gateways": [],
            "events": [],
            "decisions": [],
            "rules": [],
            "evidences": [],
            # Relationship mappings
            "task_role_map": {},  # task_id -> role_id
            "task_process_map": {},  # task_id -> process_id
            "role_decision_map": {},  # role_id -> [decision_ids]
            "entity_chunk_map": {},  # entity_id -> chunk_id (for evidence)
            # Sequence flows (task ordering)
            "sequence_flows": [],  # list of {from_task_id, to_task_id, condition}
        }
        
        # Task name to ID mapping (built as we create tasks)
        task_name_to_id = {}
        
        # Create name -> id mappings for linking
        process_name_to_id = dict(existing_processes)
        role_name_to_id = dict(existing_roles)
        
        # Convert processes - ONE PROCESS PER SECTION/SOP RULE
        # 섹션 제목/SOP 제목과 일치하는지 검증
        import re
        
        # 예상 프로세스 이름 계산 (섹션 제목 또는 SOP 제목에서)
        expected_process_name = None
        if sop_title:
            # SOP 제목에서 "(Part X)" 제거 (혹시 모를 경우 대비)
            expected_process_name = re.sub(r'\s*\(Part\s+\d+\)\s*$', '', sop_title).strip()
        elif section_heading:
            # 섹션 제목에서 "(Part X)" 제거
            expected_process_name = re.sub(r'\s*\(Part\s+\d+\)\s*$', '', section_heading).strip()
        
        if not extracted.processes:
            # 프로세스가 추출되지 않은 경우
            fallback_name = expected_process_name or section_heading or "Unknown Process"
            proc_id = generate_id()
            proc = Process(
                proc_id=proc_id,
                name=fallback_name,
                purpose="",
                description="",
                mega_process_id=None,
                major_process_id=None,
                proc_def_id=None  # fallback 케이스에서는 None (executor에서 생성)
            )
            entities["processes"].append(proc)
            process_name_to_id[proc.name.lower()] = proc_id
            if chunk_id:
                entities["entity_chunk_map"][proc_id] = chunk_id
        else:
            # LLM이 추출한 프로세스 사용 (첫 번째 프로세스만 사용 - one process per section rule)
            p = extracted.processes[0]
            extracted_process_name = p.get("name", "").strip()
            
            # 추출된 프로세스 이름이 섹션 제목/SOP 제목과 일치하는지 검증
            if expected_process_name:
                # 이름 정규화 (공백, 대소문자 무시)
                normalized_expected = expected_process_name.lower().strip()
                normalized_extracted = extracted_process_name.lower().strip()
                
                # 일치 여부 확인 (부분 일치도 허용)
                if normalized_extracted not in normalized_expected and normalized_expected not in normalized_extracted:
                    # 일치하지 않으면 섹션 제목/SOP 제목 우선 사용
                    print(f"   ⚠️ Warning: Extracted process name '{extracted_process_name}' doesn't match section/SOP '{expected_process_name}'. Using section/SOP name instead.")
                    final_process_name = expected_process_name
                else:
                    # 일치하면 추출된 이름 사용 (하지만 "(Part X)" 제거)
                    final_process_name = re.sub(r'\s*\(Part\s+\d+\)\s*$', '', extracted_process_name).strip()
            else:
                # 예상 이름이 없으면 추출된 이름 사용
                final_process_name = re.sub(r'\s*\(Part\s+\d+\)\s*$', '', extracted_process_name).strip()
            
            # mega/major 프로세스 ID 추출
            mega_process_id = p.get("mega_process_id")
            major_process_id = p.get("major_process_id")
            # 빈 문자열을 None으로 변환
            if mega_process_id == "":
                mega_process_id = None
            if major_process_id == "":
                major_process_id = None
            
            # proc_def_id 추출 (LLM이 추출한 process_id 사용)
            proc_def_id = p.get("process_id")
            if proc_def_id == "":
                proc_def_id = None
            
            proc_id = generate_id()
            proc = Process(
                proc_id=proc_id,
                name=final_process_name,
                purpose=p.get("description", ""),
                description=p.get("description", ""),
                mega_process_id=mega_process_id,
                major_process_id=major_process_id,
                proc_def_id=proc_def_id
            )
            entities["processes"].append(proc)
            process_name_to_id[proc.name.lower()] = proc_id
            if chunk_id:
                entities["entity_chunk_map"][proc_id] = chunk_id
            
            # Warn if multiple processes were extracted
            if len(extracted.processes) > 1:
                print(f"   ⚠️ Warning: {len(extracted.processes)} processes extracted from one section. Using only the first: {proc.name}")
        
        # Convert roles
        for r in extracted.roles:
            role_name = r.get("name", "Unknown Role")
            role_key = role_name.lower()
            
            # Check if role already exists
            if role_key not in role_name_to_id:
                role_id = generate_id()
                role = Role(
                    role_id=role_id,
                    name=role_name,
                    org_unit=r.get("org_unit", ""),
                    persona_hint=r.get("persona_hint", r.get("description", ""))
                )
                entities["roles"].append(role)
                role_name_to_id[role_key] = role_id
                
                if chunk_id:
                    entities["entity_chunk_map"][role_id] = chunk_id
        
        # Convert tasks with relationships
        # Check if tasks were extracted - warn if process exists but no tasks
        if not extracted.tasks and entities["processes"]:
            proc_name = entities["processes"][0].name if entities["processes"] else "Unknown"
            print(f"   ⚠️ Warning: Process '{proc_name}' extracted but no tasks found.")
            print(f"      Section heading: '{section_heading}'")
            if source_text:
                print(f"      Section content length: {len(source_text)} chars")
                print(f"      Content preview: {source_text[:100]}...")
            print(f"      This may indicate the text is too brief or unclear. Consider reviewing the source document.")
        
        for i, t in enumerate(extracted.tasks):
            task_type_str = (t.get("task_type") or "human").lower()
            task_type = TaskType.HUMAN
            if task_type_str == "agent":
                task_type = TaskType.AGENT
            elif task_type_str == "system":
                task_type = TaskType.SYSTEM
            
            task_id = generate_id()
            
            # Find parent process
            parent_process_name = (t.get("parent_process") or "").lower()
            process_id = ""
            if parent_process_name:
                process_id = process_name_to_id.get(parent_process_name, "")
            # If not found, use first extracted process
            if not process_id and entities["processes"]:
                process_id = entities["processes"][0].proc_id
            
            # Get order from extracted data or use index
            task_order = t.get("order")
            if task_order is None:
                task_order = i
            elif isinstance(task_order, (int, float)):
                task_order = int(task_order)
            elif isinstance(task_order, str):
                try:
                    task_order = int(float(task_order))
                except:
                    task_order = i
            else:
                task_order = i
            
            task_name = t.get("name", f"Task {i+1}")
            
            task = Task(
                task_id=task_id,
                process_id=process_id,
                name=task_name,
                task_type=task_type,
                description=t.get("description", ""),
                order=task_order
            )
            entities["tasks"].append(task)
            
            # Store task name -> id mapping for sequence flow resolution
            task_name_to_id[task_name.lower()] = task_id
            
            # Map task to process
            if process_id:
                entities["task_process_map"][task_id] = process_id
            
            # Find performer role
            performer_role = (t.get("performer_role") or "").lower()
            if performer_role and performer_role in role_name_to_id:
                entities["task_role_map"][task_id] = role_name_to_id[performer_role]
            
            if chunk_id:
                entities["entity_chunk_map"][task_id] = chunk_id
            
            # Store next/previous task info for later sequence flow creation
            if t.get("next_task"):
                task._next_task_name = t.get("next_task")
            if t.get("previous_task"):
                task._previous_task_name = t.get("previous_task")
        
        # Process explicit task-role mappings
        for mapping in extracted.task_role_mappings:
            task_name = (mapping.get("task_name") or "").lower()
            role_name = (mapping.get("role_name") or "").lower()
            
            # Find matching task and role
            for task in entities["tasks"]:
                if task.name.lower() == task_name or task_name in task.name.lower():
                    if role_name in role_name_to_id:
                        entities["task_role_map"][task.task_id] = role_name_to_id[role_name]
                        break
        
        # Process explicit task-process mappings
        for mapping in extracted.task_process_mappings:
            task_name = (mapping.get("task_name") or "").lower()
            process_name = (mapping.get("process_name") or "").lower()
            
            for task in entities["tasks"]:
                if task.name.lower() == task_name or task_name in task.name.lower():
                    if process_name in process_name_to_id:
                        task.process_id = process_name_to_id[process_name]
                        entities["task_process_map"][task.task_id] = process_name_to_id[process_name]
                        break
        
        # Convert gateways
        for g in extracted.gateways:
            gw_type_str = (g.get("gateway_type") or "exclusive").lower()
            gw_type = GatewayType.EXCLUSIVE
            if gw_type_str == "parallel":
                gw_type = GatewayType.PARALLEL
            elif gw_type_str == "inclusive":
                gw_type = GatewayType.INCLUSIVE
            
            gateway_id = generate_id()
            
            # Find parent process
            parent_process_name = (g.get("parent_process") or "").lower()
            process_id = process_name_to_id.get(parent_process_name, "")
            if not process_id and entities["processes"]:
                process_id = entities["processes"][0].proc_id
            
            gateway = Gateway(
                gateway_id=gateway_id,
                process_id=process_id,
                gateway_type=gw_type,
                condition=g.get("condition", ""),
                description=g.get("description", "")
            )
            entities["gateways"].append(gateway)
            
            if chunk_id:
                entities["entity_chunk_map"][gateway_id] = chunk_id
        
        # Convert events
        for e in extracted.events:
            event_type_str = (e.get("event_type") or "start").lower()
            event_type = EventType.START
            if event_type_str == "end":
                event_type = EventType.END
            elif event_type_str == "intermediate":
                event_type = EventType.INTERMEDIATE
            
            event_id = generate_id()
            
            # Find parent process
            parent_process_name = (e.get("parent_process") or "").lower()
            process_id = process_name_to_id.get(parent_process_name, "")
            if not process_id and entities["processes"]:
                process_id = entities["processes"][0].proc_id
            
            event = Event(
                event_id=event_id,
                process_id=process_id,
                event_type=event_type,
                name=e.get("name", "Event"),
                trigger=e.get("trigger", "")
            )
            entities["events"].append(event)
            
            if chunk_id:
                entities["entity_chunk_map"][event_id] = chunk_id
        
        # Convert decisions and rules with role linkage
        for d in extracted.decisions:
            decision_id = generate_id()
            decision = DMNDecision(
                decision_id=decision_id,
                name=d.get("name", "Decision"),
                description=d.get("description", ""),
                input_data=d.get("input_data", []),
                output_data=d.get("output_data", [])
            )
            entities["decisions"].append(decision)
            
            # Link decision to role
            related_role = (d.get("related_role") or "").lower()
            if related_role and related_role in role_name_to_id:
                role_id = role_name_to_id[related_role]
                if role_id not in entities["role_decision_map"]:
                    entities["role_decision_map"][role_id] = []
                entities["role_decision_map"][role_id].append(decision_id)
            
            if chunk_id:
                entities["entity_chunk_map"][decision_id] = chunk_id
        
        for r in extracted.rules:
            rule_id = generate_id()
            rule = DMNRule(
                rule_id=rule_id,
                decision_id=r.get("decision_id", ""),
                when=r.get("when", r.get("condition", "")),
                then=r.get("then", r.get("result", "")),
                confidence=r.get("confidence", 1.0)
            )
            entities["rules"].append(rule)
            
            if chunk_id:
                entities["entity_chunk_map"][rule_id] = chunk_id
        
        # Build gateway name -> id mapping
        gateway_name_to_id = {}
        for gw in entities["gateways"]:
            gateway_name_to_id[gw.name.lower()] = gw.gateway_id
        
        # Process sequence flows from extracted data (Task->Task, Task->Gateway, Gateway->Task)
        for flow in extracted.sequence_flows:
            from_name = (flow.get("from_task") or "").lower()
            to_name = (flow.get("to_task") or "").lower()
            condition = flow.get("condition", "") or ""
            
            from_id = None
            from_type = None
            to_id = None
            to_type = None
            
            # Find source: check tasks first, then gateways
            for task in entities["tasks"]:
                task_lower = task.name.lower()
                if from_name and (task_lower == from_name or from_name in task_lower or task_lower in from_name):
                    from_id = task.task_id
                    from_type = "task"
                    break
            
            if not from_id:
                # Check gateways
                for gw_name, gw_id in gateway_name_to_id.items():
                    if from_name and (gw_name == from_name or from_name in gw_name or gw_name in from_name):
                        from_id = gw_id
                        from_type = "gateway"
                        break
            
            # Find target: check tasks first, then gateways
            for task in entities["tasks"]:
                task_lower = task.name.lower()
                if to_name and (task_lower == to_name or to_name in task_lower or task_lower in to_name):
                    to_id = task.task_id
                    to_type = "task"
                    break
            
            if not to_id:
                # Check gateways
                for gw_name, gw_id in gateway_name_to_id.items():
                    if to_name and (gw_name == to_name or to_name in gw_name or gw_name in to_name):
                        to_id = gw_id
                        to_type = "gateway"
                        break
            
            if from_id and to_id:
                entities["sequence_flows"].append({
                    "from_id": from_id,
                    "from_type": from_type,
                    "to_id": to_id,
                    "to_type": to_type,
                    "condition": condition.strip() if condition else ""
                })
                
                # Log for debugging
                if condition:
                    print(f"   📍 Sequence flow with condition: {from_name} → {to_name} [{condition}]")
        
        # Also create sequence flows from next_task/previous_task attributes
        for task in entities["tasks"]:
            if hasattr(task, '_next_task_name') and task._next_task_name:
                next_name = task._next_task_name.lower()
                for other_task in entities["tasks"]:
                    if other_task.name.lower() == next_name or next_name in other_task.name.lower():
                        entities["sequence_flows"].append({
                            "from_task_id": task.task_id,
                            "to_task_id": other_task.task_id,
                            "condition": ""
                        })
                        break
        
        # Create default sequence flows based on order (within same process)
        # Group tasks by process
        tasks_by_process = {}
        for task in entities["tasks"]:
            proc_id = task.process_id or "default"
            if proc_id not in tasks_by_process:
                tasks_by_process[proc_id] = []
            tasks_by_process[proc_id].append(task)
        
        # Create sequence flows for tasks without explicit flows
        existing_flows = set()
        for flow in entities["sequence_flows"]:
            # Handle both formats: from_task_id/to_task_id or from_id/to_id
            from_id = flow.get("from_task_id") or flow.get("from_id")
            to_id = flow.get("to_task_id") or flow.get("to_id")
            if from_id and to_id:
                existing_flows.add((from_id, to_id))
        
        for proc_id, proc_tasks in tasks_by_process.items():
            # Sort by order
            sorted_tasks = sorted(proc_tasks, key=lambda t: t.order)
            
            for i in range(len(sorted_tasks) - 1):
                from_task = sorted_tasks[i]
                to_task = sorted_tasks[i + 1]
                
                # Only add if not already exists
                if (from_task.task_id, to_task.task_id) not in existing_flows:
                    entities["sequence_flows"].append({
                        "from_task_id": from_task.task_id,
                        "to_task_id": to_task.task_id,
                        "condition": ""
                    })
        
        return entities
