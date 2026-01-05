"""
BPMN XML을 processDefinition JSON으로 변환하는 모듈
프론트엔드의 convertXMLToJSON 로직을 Python으로 포팅
"""

import xml.etree.ElementTree as ET
import json
import re
import logging
from typing import Dict, Any, List, Optional
from collections import defaultdict

logger = logging.getLogger(__name__)

# BPMN 네임스페이스
BPMN_NS = {
    'bpmn': 'http://www.omg.org/spec/BPMN/20100524/MODEL',
    'bpmndi': 'http://www.omg.org/spec/BPMN/20100524/DI',
    'dc': 'http://www.omg.org/spec/DD/20100524/DC',
    'di': 'http://www.omg.org/spec/DD/20100524/DI',
    'uengine': 'http://www.uengine.org/schema/bpmn'
}


class BPMNToJSONConverter:
    """BPMN XML을 processDefinition JSON으로 변환"""
    
    def __init__(self):
        """초기화"""
        self.di_index: Dict[str, Dict] = {}  # DI Shape 인덱스 (위치 정보)
    
    def convert(
        self, 
        bpmn_xml: str, 
        process_definition_id: str, 
        process_name: str
    ) -> Dict[str, Any]:
        """
        BPMN XML을 processDefinition JSON으로 변환
        
        Args:
            bpmn_xml: BPMN XML 문자열
            process_definition_id: 프로세스 정의 ID
            process_name: 프로세스 이름
            
        Returns:
            processDefinition JSON 객체
        """
        try:
            # XML 파싱 (네임스페이스 처리)
            # ElementTree는 네임스페이스를 {namespace}localname 형식으로 처리
            root = ET.fromstring(bpmn_xml)
            
            # DI Shape 인덱스 생성 (위치 정보)
            self.di_index = self._build_di_shape_index(root)
            
            # 프로세스 추출
            processes = self._extract_processes(root)
            
            if not processes:
                logger.warning("프로세스를 찾을 수 없습니다.")
                return self._create_empty_definition(process_definition_id, process_name)
            
            # 각 프로세스 파싱
            result = {
                "processDefinitionId": process_definition_id,
                "processDefinitionName": process_name,
                "data": [],
                "roles": [],
                "events": [],
                "activities": [],
                "gateways": [],
                "subProcesses": [],
                "sequences": [],
                "participants": []
            }
            
            # Participants 추출 (collaboration에서)
            participants = self._extract_participants(root, processes)
            if participants:
                result["participants"] = participants
            
            for process in processes:
                process_data = self._parse_process(process, root)
                # 결과 병합
                result["data"].extend(process_data.get("data", []))
                result["roles"].extend(process_data.get("roles", []))
                result["events"].extend(process_data.get("events", []))
                result["activities"].extend(process_data.get("activities", []))
                result["gateways"].extend(process_data.get("gateways", []))
                result["subProcesses"].extend(process_data.get("subProcesses", []))
                result["sequences"].extend(process_data.get("sequences", []))
            
            # 중복 제거 및 정리
            result["roles"] = self._deduplicate_roles(result["roles"])
            
            logger.info(f"✅ BPMN 변환 완료: {len(result['activities'])}개 활동, {len(result['roles'])}개 역할")
            
            return result
            
        except Exception as e:
            logger.error(f"❌ BPMN XML 변환 실패: {e}", exc_info=True)
            return self._create_empty_definition(process_definition_id, process_name)
    
    def _create_empty_definition(
        self, 
        process_definition_id: str, 
        process_name: str
    ) -> Dict[str, Any]:
        """빈 processDefinition 생성"""
        return {
            "processDefinitionId": process_definition_id,
            "processDefinitionName": process_name,
            "data": [],
            "roles": [],
            "events": [],
            "activities": [],
            "gateways": [],
            "subProcesses": [],
            "sequences": [],
            "participants": []
        }
    
    def _build_di_shape_index(self, root: ET.Element) -> Dict[str, Dict]:
        """DI Shape 인덱스 생성 (위치 정보)"""
        di_index = {}
        
        try:
            # BPMNDiagram 찾기 (네임스페이스 URI 사용)
            diagrams = root.findall('.//{http://www.omg.org/spec/BPMN/20100524/DI}BPMNDiagram')
            
            for diagram in diagrams:
                plane = diagram.find('{http://www.omg.org/spec/BPMN/20100524/DI}BPMNPlane')
                if plane is None:
                    continue
                
                shapes = plane.findall('{http://www.omg.org/spec/BPMN/20100524/DI}BPMNShape')
                
                for shape in shapes:
                    bpmn_element = shape.get('bpmnElement')
                    if not bpmn_element:
                        continue
                    
                    bounds = shape.find('{http://www.omg.org/spec/DD/20100524/DC}Bounds')
                    if bounds is None:
                        continue
                    
                    try:
                        x = float(bounds.get('x', 0))
                        y = float(bounds.get('y', 0))
                        width = float(bounds.get('width', 0))
                        height = float(bounds.get('height', 0))
                        
                        di_index[bpmn_element] = {
                            'x': x,
                            'y': y,
                            'w': width,
                            'h': height
                        }
                    except (ValueError, TypeError):
                        continue
        
        except Exception as e:
            logger.warning(f"DI Shape 인덱스 생성 중 오류: {e}")
        
        return di_index
    
    def _extract_processes(self, root: ET.Element) -> List[ET.Element]:
        """프로세스 요소 추출"""
        processes = []
        
        # definitions 찾기 (네임스페이스 URI 사용)
        definitions = root.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}definitions')
        if definitions is None:
            # root가 이미 definitions인 경우
            if root.tag.endswith('}definitions') or root.tag == 'definitions':
                definitions = root
            else:
                definitions = root
        
        # 프로세스 찾기
        process_list = definitions.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}process')
        processes.extend(process_list)
        
        return processes
    
    def _parse_process(
        self, 
        process: ET.Element, 
        root: ET.Element
    ) -> Dict[str, Any]:
        """프로세스 파싱"""
        result = {
            "data": [],
            "roles": [],
            "events": [],
            "activities": [],
            "gateways": [],
            "subProcesses": [],
            "sequences": []
        }
        
        process_id = process.get('id', '')
        
        # Lane 추출 (Role)
        lanes = self._extract_lanes(process)
        result["roles"] = self._build_roles_from_lanes(lanes)
        
        # Lane 인덱스 생성 (flowNodeRef → lane name)
        lane_index = self._build_lane_index(lanes)
        
        # 프로세스 변수 추출
        result["data"] = self._extract_variables(process)
        
        # 이벤트 추출
        result["events"] = self._extract_events(process, lanes, [])
        
        # 액티비티 추출
        result["activities"] = self._extract_activities(process, lanes, [])
        
        # 게이트웨이 추출
        result["gateways"] = self._extract_gateways(process, lanes, [])
        
        # 서브프로세스 추출
        result["subProcesses"] = self._extract_subprocesses(process, lanes, process_id)
        
        # 시퀀스 플로우 추출
        result["sequences"] = self._extract_sequences(process)
        
        return result
    
    def _extract_lanes(self, process: ET.Element) -> List[ET.Element]:
        """Lane 추출"""
        lanes = []
        
        lane_set = process.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}laneSet')
        if lane_set is not None:
            lane_list = lane_set.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}lane')
            lanes.extend(lane_list)
        
        return lanes
    
    def _build_lane_index(self, lanes: List[ET.Element]) -> Dict[str, str]:
        """Lane 인덱스 생성 (flowNodeRef → lane name)"""
        lane_index = {}
        
        for lane in lanes:
            lane_name = lane.get('name', 'Unknown')
            # flowNodeRef는 텍스트 노드일 수도 있고 요소일 수도 있음
            flow_node_refs = lane.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}flowNodeRef')
            
            for ref in flow_node_refs:
                node_id = ref.text if ref.text else ref.get('id')
                if node_id:
                    lane_index[node_id] = lane_name
        
        return lane_index
    
    def _build_roles_from_lanes(self, lanes: List[ET.Element]) -> List[Dict[str, Any]]:
        """Lane에서 Role 생성"""
        roles = []
        
        for lane in lanes:
            lane_name = lane.get('name', 'Unknown')
            
            # ExtensionElements에서 endpoint 추출
            endpoint = ''
            default_endpoint = ''
            
            ext_elements = lane.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}extensionElements')
            if ext_elements is not None:
                props = ext_elements.find('{http://www.uengine.org/schema/bpmn}properties')
                if props is not None:
                    props_json = props.find('{http://www.uengine.org/schema/bpmn}json')
                    if props_json is not None and props_json.text:
                        try:
                            json_data = json.loads(props_json.text)
                            role_resolution = json_data.get('roleResolutionContext', {})
                            endpoint = role_resolution.get('endpoint', '')
                            if role_resolution.get('_type') == 'org.uengine.kernel.DirectRoleResolutionContext':
                                default_endpoint = endpoint
                        except json.JSONDecodeError:
                            pass
            
            # UUID 검증
            if endpoint and not self._is_uuid(endpoint):
                endpoint = ''
            if default_endpoint and not self._is_uuid(default_endpoint):
                default_endpoint = ''
            
            roles.append({
                "name": lane_name,
                "endpoint": endpoint,
                "resolutionRule": None,
                "default": default_endpoint
            })
        
        return roles
    
    def _is_uuid(self, value: str) -> bool:
        """UUID 형식 검증"""
        uuid_pattern = re.compile(
            r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
            re.IGNORECASE
        )
        return bool(uuid_pattern.match(value)) if value else False
    
    def _extract_variables(self, process: ET.Element) -> List[Dict[str, Any]]:
        """프로세스 변수 추출"""
        variables = []
        
        ext_elements = process.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}extensionElements')
        if ext_elements is not None:
            props = ext_elements.find('{http://www.uengine.org/schema/bpmn}properties')
            if props is not None:
                var_list = props.findall('{http://www.uengine.org/schema/bpmn}variable')
                
                for var_elem in var_list:
                    var_name = var_elem.get('name', '')
                    var_desc = var_elem.get('description', '')
                    var_type = var_elem.get('type', 'string')
                    
                    variables.append({
                        "name": var_name,
                        "description": var_desc or f"{var_name} description",
                        "type": var_type
                    })
        
        return variables
    
    def _extract_events(
        self, 
        process: ET.Element, 
        lanes: List[ET.Element],
        parent_lanes: List[ET.Element]
    ) -> List[Dict[str, Any]]:
        """이벤트 추출"""
        events = []
        
        # 모든 이벤트 타입 찾기 (네임스페이스 URI 사용)
        event_types = [
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}startEvent', 'startEvent'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}endEvent', 'endEvent'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}intermediateCatchEvent', 'intermediateCatchEvent'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}intermediateThrowEvent', 'intermediateThrowEvent')
        ]
        
        lane_index = self._build_lane_index(lanes)
        
        for event_ns, event_type_name in event_types:
            event_list = process.findall(event_ns)
            
            for event in event_list:
                event_id = event.get('id', '')
                event_name = event.get('name', '')
                
                # Role 결정 (Lane에서)
                role = lane_index.get(event_id, 'Unknown')
                
                # Definition 타입 찾기
                definition_type = None
                for child in event:
                    if 'Definition' in child.tag:
                        # 네임스페이스 제거
                        definition_type = child.tag.split('}')[-1] if '}' in child.tag else child.tag
                        break
                
                # Properties 추출
                properties = self._extract_properties(event)
                
                events.append({
                    "name": event_name,
                    "id": event_id,
                    "type": event_type_name,
                    "description": "start event" if 'start' in event_type_name else "end event",
                    "role": role,
                    "process": process.get('id', ''),
                    "definitionType": definition_type,
                    "properties": json.dumps(properties) if properties else "{}"
                })
        
        return events
    
    def _extract_activities(
        self, 
        process: ET.Element, 
        lanes: List[ET.Element],
        parent_lanes: List[ET.Element]
    ) -> List[Dict[str, Any]]:
        """액티비티 추출"""
        activities = []
        
        # 모든 태스크 타입 찾기 (네임스페이스 URI 사용)
        task_types = [
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}task', 'task'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}userTask', 'userTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}serviceTask', 'serviceTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}scriptTask', 'scriptTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}businessRuleTask', 'businessRuleTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}sendTask', 'sendTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}receiveTask', 'receiveTask'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}manualTask', 'manualTask')
        ]
        
        lane_index = self._build_lane_index(lanes)
        
        for task_ns, task_type_name in task_types:
            task_list = process.findall(task_ns)
            
            for task in task_list:
                task_id = task.get('id', '')
                task_name = task.get('name', '')
                
                # Role 결정 (Lane에서)
                role = lane_index.get(task_id, 'Unknown')
                
                # Properties 추출
                props_json = self._extract_properties_json(task)
                
                # Properties에서 role 오버라이드
                if props_json and 'role' in props_json:
                    role = props_json.get('role', role)
                
                activity = {
                    "name": task_name,
                    "id": task_id,
                    "type": task_type_name,
                    "description": props_json.get('description', '') if props_json else '',
                    "instruction": props_json.get('instruction', '') if props_json else '',
                    "process": process.get('id', ''),
                    "attachedEvents": None,
                    "agent": props_json.get('agent', '') if props_json else '',
                    "agentMode": props_json.get('agentMode', '') if props_json else '',
                    "orchestration": props_json.get('orchestration', '') if props_json else '',
                    "attachments": props_json.get('attachments', []) if props_json else [],
                    "inputData": props_json.get('inputData', []) if props_json else [],
                    "tool": props_json.get('tool', 'formHandler:defaultform') if props_json else 'formHandler:defaultform',
                    "role": role,
                    "duration": props_json.get('duration', 5) if props_json else 5,
                    "checkpoints": props_json.get('checkpoints', None) if props_json else None
                }
                
                # variableForHtmlFormContext 처리
                if props_json and 'variableForHtmlFormContext' in props_json:
                    var_context = props_json['variableForHtmlFormContext']
                    if isinstance(var_context, dict) and 'name' in var_context:
                        activity["tool"] = f"formHandler:{var_context['name']}"
                
                activities.append(activity)
        
        return activities
    
    def _extract_gateways(
        self, 
        process: ET.Element, 
        lanes: List[ET.Element],
        parent_lanes: List[ET.Element]
    ) -> List[Dict[str, Any]]:
        """게이트웨이 추출"""
        gateways = []
        
        gateway_types = [
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}exclusiveGateway', 'exclusiveGateway'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}inclusiveGateway', 'inclusiveGateway'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}parallelGateway', 'parallelGateway'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}eventBasedGateway', 'eventBasedGateway'),
            ('{http://www.omg.org/spec/BPMN/20100524/MODEL}complexGateway', 'complexGateway')
        ]
        
        lane_index = self._build_lane_index(lanes)
        
        for gateway_ns, gateway_type_name in gateway_types:
            gateway_list = process.findall(gateway_ns)
            
            for gateway in gateway_list:
                gateway_id = gateway.get('id', '')
                gateway_name = gateway.get('name', 'Gateway')
                
                # Role 결정
                role = lane_index.get(gateway_id, 'Unknown')
                
                # Properties 추출
                props_json = self._extract_properties_json(gateway)
                condition = props_json.get('condition', '') if props_json else ''
                
                gateways.append({
                    "id": gateway_id,
                    "name": gateway_name,
                    "type": gateway_type_name,
                    "description": f"{gateway_name} description",
                    "process": process.get('id', ''),
                    "role": role,
                    "condition": condition,
                    "properties": json.dumps(props_json) if props_json else "{}"
                })
        
        return gateways
    
    def _extract_subprocesses(
        self, 
        process: ET.Element, 
        lanes: List[ET.Element],
        parent_process_id: str
    ) -> List[Dict[str, Any]]:
        """서브프로세스 추출 (재귀 처리)"""
        subprocesses = []
        
        subprocess_list = process.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}subProcess')
        
        for subprocess in subprocess_list:
            subprocess_id = subprocess.get('id', '')
            subprocess_name = subprocess.get('name', '')
            
            # Role 결정
            lane_index = self._build_lane_index(lanes)
            role = lane_index.get(subprocess_id, 'Unknown')
            
            # Properties 추출
            props_json = self._extract_properties_json(subprocess)
            
            # 재귀적으로 자식 요소 추출
            children = {
                "data": self._extract_variables(subprocess),
                "roles": self._build_roles_from_lanes(self._extract_lanes(subprocess)),
                "events": self._extract_events(subprocess, self._extract_lanes(subprocess), lanes),
                "activities": self._extract_activities(subprocess, self._extract_lanes(subprocess), lanes),
                "gateways": self._extract_gateways(subprocess, self._extract_lanes(subprocess), lanes),
                "subProcesses": [],  # 중첩 서브프로세스는 일단 빈 배열
                "sequences": self._extract_sequences(subprocess)
            }
            
            subprocesses.append({
                "id": subprocess_id,
                "name": subprocess_name,
                "type": "subProcess",
                "role": role,
                "process": process.get('id', ''),
                "duration": props_json.get('duration', 5) if props_json else 5,
                "properties": json.dumps(props_json) if props_json else "{}",
                "attachedEvents": None,
                "children": {
                    "processDefinitionName": None,
                    "processDefinitionId": parent_process_id,
                    "data": children["data"],
                    "roles": children["roles"],
                    "events": children["events"],
                    "activities": children["activities"],
                    "gateways": children["gateways"],
                    "sequences": children["sequences"],
                    "subProcesses": children["subProcesses"]
                }
            })
        
        return subprocesses
    
    def _extract_sequences(self, process: ET.Element) -> List[Dict[str, Any]]:
        """시퀀스 플로우 추출"""
        sequences = []
        
        sequence_list = process.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}sequenceFlow')
        
        for sequence in sequence_list:
            seq_id = sequence.get('id', '')
            seq_name = sequence.get('name', '')
            source = sequence.get('sourceRef', '')
            target = sequence.get('targetRef', '')
            
            # Condition 추출
            condition = ''
            condition_elem = sequence.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}conditionExpression')
            if condition_elem is not None:
                condition = condition_elem.text or ''
            
            # ExtensionElements에서 condition 추출
            ext_elements = sequence.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}extensionElements')
            if ext_elements is not None:
                props = ext_elements.find('{http://www.uengine.org/schema/bpmn}properties')
                if props is not None:
                    props_json = props.find('{http://www.uengine.org/schema/bpmn}json')
                    if props_json is not None and props_json.text:
                        try:
                            json_data = json.loads(props_json.text)
                            condition = json_data.get('condition', condition)
                        except json.JSONDecodeError:
                            pass
            
            sequences.append({
                "id": seq_id,
                "name": seq_name or '',
                "source": source,
                "target": target,
                "condition": condition,
                "properties": "{}"
            })
        
        return sequences
    
    def _extract_properties(self, element: ET.Element) -> Dict[str, Any]:
        """ExtensionElements에서 properties 추출"""
        ext_elements = element.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}extensionElements')
        if ext_elements is None:
            return {}
        
        props = ext_elements.find('{http://www.uengine.org/schema/bpmn}properties')
        if props is None:
            return {}
        
        props_json = props.find('{http://www.uengine.org/schema/bpmn}json')
        if props_json is None or not props_json.text:
            return {}
        
        try:
            return json.loads(props_json.text)
        except json.JSONDecodeError:
            return {}
    
    def _extract_properties_json(self, element: ET.Element) -> Optional[Dict[str, Any]]:
        """ExtensionElements에서 properties JSON 추출"""
        return self._extract_properties(element)
    
    def _deduplicate_roles(self, roles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """역할 중복 제거"""
        seen = {}
        unique_roles = []
        
        for role in roles:
            role_name = role.get('name', '')
            if role_name and role_name not in seen:
                seen[role_name] = True
                unique_roles.append(role)
        
        return unique_roles
    
    def _extract_participants(self, root: ET.Element, processes: List[ET.Element]) -> Optional[Dict[str, Any]]:
        """Collaboration에서 Participant 추출"""
        try:
            # definitions 찾기
            definitions = root.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}definitions')
            if definitions is None:
                definitions = root
            
            # collaboration 찾기
            collaboration = definitions.find('{http://www.omg.org/spec/BPMN/20100524/MODEL}collaboration')
            if collaboration is not None:
                participant_list = collaboration.findall('{http://www.omg.org/spec/BPMN/20100524/MODEL}participant')
                
                if participant_list and processes:
                    # 첫 번째 participant와 첫 번째 process 매칭
                    participant = participant_list[0]
                    process = processes[0]
                    
                    participants = {
                        "id": participant.get('id', 'Participant'),
                        "name": participant.get('name', process.get('name', '')),
                        "processRef": participant.get('processRef', process.get('id', ''))
                    }
                    return participants
        except Exception as e:
            logger.warning(f"Participant 추출 중 오류: {e}")
        
        return None

