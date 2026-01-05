"""PDF text and structure extraction."""
import hashlib
import re
from pathlib import Path
from typing import Generator, Optional

import pdfplumber
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field

from ..models.entities import Document, Section, ReferenceChunk, generate_id
from ..config import Config


class SOPBoundary(BaseModel):
    """SOP boundary information."""
    title: str = Field(description="SOP title or heading")
    page_from: int = Field(description="Starting page number (1-indexed)")
    page_to: int = Field(description="Ending page number (1-indexed)")


class SOPBoundaries(BaseModel):
    """List of SOP boundaries."""
    sops: list[SOPBoundary] = Field(default_factory=list, description="List of SOP boundaries")


class SectionInfo(BaseModel):
    """Section information within an SOP."""
    heading: str = Field(description="Section heading or title")
    level: int = Field(description="Section level (1=top level, 2=sub-section, etc.)", default=2)
    page_from: int = Field(description="Starting page number within the SOP")
    page_to: int = Field(description="Ending page number within the SOP")
    content_preview: str = Field(description="Brief preview of section content", default="")


class SOPSectionStructure(BaseModel):
    """Section structure within an SOP."""
    sections: list[SectionInfo] = Field(default_factory=list, description="List of sections in the SOP")


SOP_IDENTIFICATION_PROMPT = """당신은 문서 구조 분석 전문가입니다.
주어진 문서에서 SOP(표준작업절차, Standard Operating Procedure) 또는 독립적인 업무 프로세스의 경계를 식별해주세요.

**중요: 문서 제목과 SOP 제목을 구분하세요.**
- 문서 제목 (예: "행정·공공기관 정보시스템 표준운영절차")은 SOP가 아닙니다.
- SOP는 문서 내부의 구체적인 업무 프로세스입니다 (예: "요청관리 프로세스", "변경관리 절차", "장애관리 절차서" 등).

SOP란:
- 독립적인 업무 절차나 프로세스를 설명하는 단위
- "절차", "프로세스", "업무", "처리", "절차서", "매뉴얼", "작업지침" 등의 키워드를 포함할 수 있음
- 구체적인 업무 영역을 다루는 제목 (예: "요청관리", "변경관리", "장애관리", "구성관리" 등)
- 문서에 하나의 SOP만 있을 수도 있고, 여러 개의 SOP가 있을 수도 있음
- 각 SOP는 독립적인 제목이나 헤딩을 가질 수 있음

**SOP 식별 규칙:**
1. 문서 전체 제목은 SOP가 아닙니다. 문서 내부의 구체적인 프로세스 제목을 찾으세요.
2. "제N장", "제N절" 같은 장절 구조는 SOP가 아닐 수 있습니다. 구체적인 업무 프로세스 이름을 찾으세요.
3. "요청관리", "변경관리", "장애관리" 같은 구체적인 업무 영역 이름이 SOP입니다.
4. 각 SOP는 독립적인 시작과 끝이 있어야 합니다.

문서의 페이지별 텍스트가 제공됩니다. 각 SOP의 다음 정보를 식별해주세요:
1. SOP 제목 (구체적인 업무 프로세스 이름, 문서 전체 제목이 아님)
2. 시작 페이지 번호
3. 종료 페이지 번호

만약 문서 전체가 하나의 SOP라면, 하나의 항목만 반환하세요.
만약 여러 SOP가 있다면, 각각의 경계를 식별해주세요.

응답 형식:
{{
  "sops": [
    {{
      "title": "SOP 제목 또는 첫 번째 주요 헤딩",
      "page_from": 시작_페이지_번호,
      "page_to": 종료_페이지_번호
    }}
  ]
}}

문서 내용:
{text}

JSON 형식으로만 응답하세요. 마크다운 코드 블록 없이 순수 JSON만 반환해주세요."""


SOP_SECTION_EXTRACTION_PROMPT = """당신은 문서 구조 분석 전문가입니다.
주어진 SOP(표준작업절차) 내부에서 섹션 구조를 식별해주세요.

SOP 제목: {sop_title}
페이지 범위: {page_from}페이지 ~ {page_to}페이지

이 SOP 내부의 섹션들을 식별하고, 각 섹션의 다음 정보를 추출해주세요:
1. 섹션 제목/헤딩
2. 섹션 레벨 (1=최상위, 2=하위, 3=하하위 등)
3. 시작 페이지 번호 (SOP 내부 기준)
4. 종료 페이지 번호 (SOP 내부 기준)
5. 내용 미리보기 (첫 1-2문장)

섹션이 없는 경우 빈 배열을 반환하세요.

응답 형식:
{{
  "sections": [
    {{
      "heading": "섹션 제목",
      "level": 2,
      "page_from": 시작_페이지_번호,
      "page_to": 종료_페이지_번호,
      "content_preview": "내용 미리보기..."
    }}
  ]
}}

SOP 내용:
{text}

JSON 형식으로만 응답하세요. 마크다운 코드 블록 없이 순수 JSON만 반환해주세요."""


class PDFExtractor:
    """Extract text and structure from PDF files."""
    
    def __init__(self, chunk_size: int = None, chunk_overlap: int = None, chunking_strategy: str = None):
        self.chunk_size = chunk_size or Config.CHUNK_SIZE
        self.chunk_overlap = chunk_overlap or Config.CHUNK_OVERLAP
        self.chunking_strategy = chunking_strategy or Config.CHUNKING_STRATEGY
        # Lazy initialization of LLM
        self._llm: Optional[ChatOpenAI] = None
        self._sop_parser: Optional[JsonOutputParser] = None
        self._section_parser: Optional[JsonOutputParser] = None
    
    def _get_llm(self) -> ChatOpenAI:
        """Get or initialize LLM for SOP identification."""
        if self._llm is None:
            llm_kwargs = {
                "model": Config.OPENAI_MODEL,
                "api_key": Config.OPENAI_API_KEY,
                "temperature": 0
            }
            if Config.OPENAI_BASE_URL:
                llm_kwargs["base_url"] = Config.OPENAI_BASE_URL
            self._llm = ChatOpenAI(**llm_kwargs)
        return self._llm
    
    def _get_sop_parser(self) -> JsonOutputParser:
        """Get or initialize parser for SOP boundaries."""
        if self._sop_parser is None:
            self._sop_parser = JsonOutputParser(pydantic_object=SOPBoundaries)
        return self._sop_parser
    
    def _get_section_parser(self) -> JsonOutputParser:
        """Get or initialize parser for section structure."""
        if self._section_parser is None:
            self._section_parser = JsonOutputParser(pydantic_object=SOPSectionStructure)
        return self._section_parser
    
    def extract_document(self, pdf_path: str) -> tuple[Document, list[Section], list[ReferenceChunk]]:
        """Extract document structure and content from PDF."""
        path = Path(pdf_path)
        
        with pdfplumber.open(path) as pdf:
            page_count = len(pdf.pages)
            
            # Create document
            doc = Document(
                doc_id=generate_id(),
                title=path.stem,
                source=str(path),
                page_count=page_count
            )
            
            # Extract all text with page info
            all_text = []
            page_texts = {}
            
            for i, page in enumerate(pdf.pages):
                text = page.extract_text() or ""
                page_texts[i + 1] = text
                all_text.append((i + 1, text))
            
            # Extract sections (SOP-based segmentation using LLM)
            sections = self._extract_sections(doc.doc_id, all_text)
            
            # Create reference chunks
            if self.chunking_strategy == "semantic":
                chunks = self._create_semantic_chunks(doc.doc_id, page_texts)
            else:
                chunks = self._create_chunks(doc.doc_id, page_texts)
            
            return doc, sections, chunks
    
    def _identify_sops(
        self, 
        page_texts: list[tuple[int, str]]
    ) -> list[dict]:
        """Identify SOP boundaries using LLM.
        
        Returns:
            List of SOP boundaries: [{"title": "...", "page_from": 1, "page_to": 10}, ...]
        """
        if not page_texts:
            return []
        
        try:
            # Prepare text with page numbers for LLM
            text_with_pages = []
            for page_num, text in page_texts:
                text_with_pages.append(f"[페이지 {page_num}]\n{text}")
            
            full_text = "\n\n".join(text_with_pages)
            
            # Create prompt and chain
            prompt = ChatPromptTemplate.from_template(SOP_IDENTIFICATION_PROMPT)
            parser = self._get_sop_parser()
            llm = self._get_llm()
            chain = prompt | llm | parser
            
            # Call LLM
            result = chain.invoke({"text": full_text})
            boundaries = SOPBoundaries(**result)
            
            # Convert to list of dicts
            sops = []
            for sop in boundaries.sops:
                sops.append({
                    "title": sop.title,
                    "page_from": sop.page_from,
                    "page_to": sop.page_to
                })
            
            # Validate page numbers
            max_page = max(page_num for page_num, _ in page_texts)
            validated_sops = []
            for sop in sops:
                # Ensure page numbers are valid
                page_from = max(1, min(sop["page_from"], max_page))
                page_to = max(page_from, min(sop["page_to"], max_page))
                validated_sops.append({
                    "title": sop["title"],
                    "page_from": page_from,
                    "page_to": page_to
                })
            
            if validated_sops:
                return validated_sops
            else:
                # Fallback: treat entire document as one SOP
                return [{
                    "title": "Document Content",
                    "page_from": 1,
                    "page_to": max_page
                }]
                
        except Exception as e:
            print(f"Warning: SOP identification failed: {e}")
            # Fallback: treat entire document as one SOP
            max_page = max(page_num for page_num, _ in page_texts) if page_texts else 1
            return [{
                "title": "Document Content",
                "page_from": 1,
                "page_to": max_page
            }]
    
    def _extract_sections_from_sop(
        self,
        doc_id: str,
        sop_title: str,
        sop_pages: list[tuple[int, str]],
        absolute_page_from: int
    ) -> list[Section]:
        """Extract sections from a single SOP using LLM.
        
        Args:
            doc_id: Document ID
            sop_title: SOP title
            sop_pages: List of (page_num, text) tuples within the SOP
            absolute_page_from: Absolute starting page number of the SOP in the document
        """
        if not sop_pages:
            return []
        
        try:
            # Prepare text with page numbers (relative to SOP start)
            text_with_pages = []
            for page_num, text in sop_pages:
                relative_page = page_num - absolute_page_from + 1
                text_with_pages.append(f"[페이지 {relative_page}]\n{text}")
            
            sop_text = "\n\n".join(text_with_pages)
            
            # Create prompt and chain
            prompt = ChatPromptTemplate.from_template(SOP_SECTION_EXTRACTION_PROMPT)
            parser = self._get_section_parser()
            llm = self._get_llm()
            chain = prompt | llm | parser
            
            # Call LLM
            max_relative_page = len(sop_pages)
            result = chain.invoke({
                "sop_title": sop_title,
                "page_from": 1,
                "page_to": max_relative_page,
                "text": sop_text
            })
            
            structure = SOPSectionStructure(**result)
            
            # Convert to Section objects
            sections = []
            for sec_info in structure.sections:
                # Convert relative page numbers to absolute page numbers
                abs_page_from = absolute_page_from + sec_info.page_from - 1
                abs_page_to = absolute_page_from + sec_info.page_to - 1
                
                # Get content for this section
                section_content = self._extract_section_content(
                    sop_pages, sec_info.page_from, sec_info.page_to
                )
                
                section = Section(
                    section_id=generate_id(),
                    doc_id=doc_id,
                    heading=sec_info.heading,
                    level=sec_info.level,
                    page_from=abs_page_from,
                    page_to=abs_page_to,
                    content=section_content
                )
                sections.append(section)
            
            return sections
            
        except Exception as e:
            print(f"Warning: Section extraction failed for SOP '{sop_title}': {e}")
            # Fallback: create one section for the entire SOP
            full_content = "\n".join(text for _, text in sop_pages)
            abs_page_to = sop_pages[-1][0] if sop_pages else absolute_page_from
            return [Section(
                section_id=generate_id(),
                doc_id=doc_id,
                heading=sop_title,
                level=1,
                page_from=absolute_page_from,
                page_to=abs_page_to,
                content=full_content
            )]
    
    def _extract_section_content(
        self,
        sop_pages: list[tuple[int, str]],
        relative_page_from: int,
        relative_page_to: int
    ) -> str:
        """Extract content for a section within an SOP.
        
        Args:
            sop_pages: List of (page_num, text) tuples within the SOP
            relative_page_from: Starting page number relative to SOP start (1-indexed)
            relative_page_to: Ending page number relative to SOP start (1-indexed)
        """
        content_parts = []
        # Convert 1-indexed relative page numbers to 0-indexed list indices
        start_idx = max(0, relative_page_from - 1)
        end_idx = min(len(sop_pages), relative_page_to)
        
        for idx in range(start_idx, end_idx):
            if idx < len(sop_pages):
                _, text = sop_pages[idx]
                content_parts.append(text)
        return "\n".join(content_parts)
    
    def _extract_sections(
        self, 
        doc_id: str, 
        page_texts: list[tuple[int, str]]
    ) -> list[Section]:
        """Extract section hierarchy from document using SOP-based segmentation.
        
        Each SOP is converted to one or more Sections based on size limits.
        Large SOPs are split into multiple Sections to fit within LLM token limits.
        """
        if not page_texts:
            # If no pages, return empty list or one section
            full_text = ""
            return [Section(
                section_id=generate_id(),
                doc_id=doc_id,
                heading="Document Content",
                level=1,
                page_from=1,
                page_to=1,
                content=full_text
            )]
        
        all_sections = []
        
        # Step 1: Identify SOP boundaries
        sop_boundaries = self._identify_sops(page_texts)
        
        # Maximum section size to fit within LLM token limits (approximately 8000 characters)
        # This allows room for prompt overhead while staying within safe token limits
        MAX_SECTION_SIZE = 8000
        
        # Step 2: Convert each SOP to Section(s), splitting if too large
        for sop in sop_boundaries:
            sop_title = sop["title"]
            sop_page_from = sop["page_from"]
            sop_page_to = sop["page_to"]
            
            # Extract pages for this SOP
            sop_pages = [
                (page_num, text) 
                for page_num, text in page_texts 
                if sop_page_from <= page_num <= sop_page_to
            ]
            
            if not sop_pages:
                continue
            
            # Combine all text for this SOP
            full_sop_text = "\n".join(text for _, text in sop_pages)
            
            # If SOP content is small enough, create a single section
            if len(full_sop_text) <= MAX_SECTION_SIZE:
                abs_page_to = sop_pages[-1][0] if sop_pages else sop_page_from
                section = Section(
                    section_id=generate_id(),
                    doc_id=doc_id,
                    heading=sop_title,
                    level=1,
                    page_from=sop_page_from,
                    page_to=abs_page_to,
                    content=full_sop_text,
                    sop_title=sop_title  # 원본 SOP 제목 저장
                )
                all_sections.append(section)
            else:
                # Split large SOP into multiple sections by pages
                # IMPORTANT: All sections from the same SOP should use the same heading (no Part numbers)
                # This ensures they are treated as one process
                current_section_pages = []
                current_section_text = ""
                current_page_from = sop_page_from
                
                for page_num, text in sop_pages:
                    # Check if adding this page would exceed the limit
                    if current_section_text and len(current_section_text) + len(text) > MAX_SECTION_SIZE:
                        # Save current section
                        abs_page_to = current_section_pages[-1][0] if current_section_pages else current_page_from
                        # Use SOP title directly, without Part number
                        section = Section(
                            section_id=generate_id(),
                            doc_id=doc_id,
                            heading=sop_title,  # Part 제거: 원본 SOP 제목만 사용
                            level=1,
                            page_from=current_page_from,
                            page_to=abs_page_to,
                            content=current_section_text,
                            sop_title=sop_title  # 원본 SOP 제목 저장
                        )
                        all_sections.append(section)
                        
                        # Start new section
                        current_section_pages = [(page_num, text)]
                        current_section_text = text
                        current_page_from = page_num
                    else:
                        current_section_pages.append((page_num, text))
                        if current_section_text:
                            current_section_text += "\n" + text
                        else:
                            current_section_text = text
                
                # Save the last section
                if current_section_text:
                    abs_page_to = current_section_pages[-1][0] if current_section_pages else current_page_from
                    # Use SOP title directly, without Part number
                    section = Section(
                        section_id=generate_id(),
                        doc_id=doc_id,
                        heading=sop_title,  # Part 제거: 원본 SOP 제목만 사용
                        level=1,
                        page_from=current_page_from,
                        page_to=abs_page_to,
                        content=current_section_text,
                        sop_title=sop_title  # 원본 SOP 제목 저장
                    )
                    all_sections.append(section)
        
        # Step 3: If no sections were extracted, create a fallback section
        if not all_sections:
            full_text = "\n".join(text for _, text in page_texts)
            all_sections.append(Section(
                section_id=generate_id(),
                doc_id=doc_id,
                heading="Document Content",
                level=1,
                page_from=page_texts[0][0] if page_texts else 1,
                page_to=page_texts[-1][0] if page_texts else 1,
                content=full_text
            ))
        
        return all_sections
    
    def _create_chunks(
        self, 
        doc_id: str, 
        page_texts: dict[int, str]
    ) -> list[ReferenceChunk]:
        """Create overlapping text chunks for embedding."""
        chunks = []
        
        for page_num, text in page_texts.items():
            if not text.strip():
                continue
            
            # Split into sentences/paragraphs
            paragraphs = re.split(r'\n\s*\n', text)
            
            current_chunk = ""
            chunk_start = 0
            
            for para in paragraphs:
                para = para.strip()
                if not para:
                    continue
                
                if len(current_chunk) + len(para) > self.chunk_size:
                    # Save current chunk
                    if current_chunk:
                        chunks.append(self._create_chunk(
                            doc_id, page_num, chunk_start, current_chunk
                        ))
                    
                    # Start new chunk with overlap
                    overlap_text = current_chunk[-self.chunk_overlap:] if len(current_chunk) > self.chunk_overlap else current_chunk
                    current_chunk = overlap_text + " " + para
                    chunk_start = chunk_start + len(current_chunk) - len(overlap_text) - len(para) - 1
                else:
                    current_chunk += ("\n\n" if current_chunk else "") + para
            
            # Save remaining chunk
            if current_chunk:
                chunks.append(self._create_chunk(
                    doc_id, page_num, chunk_start, current_chunk
                ))
        
        return chunks
    
    def _create_semantic_chunks(
        self, 
        doc_id: str, 
        page_texts: dict[int, str]
    ) -> list[ReferenceChunk]:
        """Create semantic chunks based on sections/paragraphs to minimize overlap."""
        chunks = []
        
        # Combine all pages
        full_text = []
        for page_num in sorted(page_texts.keys()):
            text = page_texts[page_num]
            if text.strip():
                full_text.append((page_num, text))
        
        if not full_text:
            return chunks
        
        # Split by major sections (double newlines, headings)
        sections = []
        current_section = []
        current_page = full_text[0][0]
        
        for page_num, text in full_text:
            # Split by paragraphs (double newlines)
            paragraphs = re.split(r'\n\s*\n+', text)
            
            for para in paragraphs:
                para = para.strip()
                if not para:
                    continue
                
                # Add paragraph to current section
                # If current section is large enough, start new section
                if current_section and len('\n\n'.join(current_section)) > self.chunk_size * 0.5:
                    sections.append((current_page, '\n\n'.join(current_section)))
                    current_section = [para]
                    current_page = page_num
                else:
                    current_section.append(para)
                    current_page = page_num
        
        # Add last section
        if current_section:
            sections.append((current_page, '\n\n'.join(current_section)))
        
        # Create chunks from sections (minimal overlap)
        for i, (page_num, section_text) in enumerate(sections):
            # If section is too large, split it
            if len(section_text) > self.chunk_size * 1.5:
                # Split large section
                paragraphs = re.split(r'\n\s*\n+', section_text)
                current_chunk = ""
                chunk_start = 0
                
                for para in paragraphs:
                    para = para.strip()
                    if not para:
                        continue
                    
                    if len(current_chunk) + len(para) > self.chunk_size:
                        if current_chunk:
                            chunks.append(self._create_chunk(
                                doc_id, page_num, chunk_start, current_chunk
                            ))
                        current_chunk = para
                        chunk_start = 0
                    else:
                        current_chunk += ("\n\n" if current_chunk else "") + para
                
                if current_chunk:
                    chunks.append(self._create_chunk(
                        doc_id, page_num, chunk_start, current_chunk
                    ))
            else:
                # Use entire section as chunk (minimal overlap with previous)
                if i > 0 and self.chunk_overlap > 0:
                    # Add minimal overlap from previous chunk
                    prev_chunk = chunks[-1].text if chunks else ""
                    overlap = prev_chunk[-min(self.chunk_overlap, len(prev_chunk)):] if prev_chunk else ""
                    if overlap:
                        section_text = overlap + "\n\n" + section_text
                
                chunks.append(self._create_chunk(
                    doc_id, page_num, 0, section_text
                ))
        
        return chunks
    
    def _create_chunk(
        self, 
        doc_id: str, 
        page: int, 
        start: int, 
        text: str
    ) -> ReferenceChunk:
        """Create a single reference chunk."""
        text_hash = hashlib.md5(text.encode()).hexdigest()
        
        return ReferenceChunk(
            chunk_id=generate_id(),
            doc_id=doc_id,
            page=page,
            span=f"{start}:{start + len(text)}",
            text=text,
            hash=text_hash
        )
    
    def iter_chunks(self, pdf_path: str) -> Generator[ReferenceChunk, None, None]:
        """Stream chunks from PDF for incremental processing."""
        _, _, chunks = self.extract_document(pdf_path)
        for chunk in chunks:
            yield chunk




