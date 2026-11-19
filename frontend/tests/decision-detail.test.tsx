import {describe,it,expect,vi} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import {DecisionDetail,type Decision} from '../src/components/panels/DecisionDetail';
const base:Decision={id:'D1',run_id:'run1',kind:'REPAIR',title:'R07 设备恢复审批',description:'测试',recommendation:'检查证据',status:'PENDING_APPROVAL',priority:'MEDIUM',squad_ids:['s1'],version:1,planVersion:1,created_at:100,evidence:{},history:[],riskLevel:'MEDIUM',approvalMode:'HUMAN_REQUIRED',approvalStatus:'PENDING',safetyCheckStatus:'READY',executionStatus:'NOT_STARTED',verificationStatus:'NOT_STARTED',physicalVerificationStatus:'UNVERIFIED'};
function html(d:Decision){return renderToStaticMarkup(<DecisionDetail decision={d} ready busy={false} onAction={vi.fn()} onClose={vi.fn()} onSquad={vi.fn()} onRobot={vi.fn()}/>)}
describe('decision state presentation',()=>{
 it('highlights approval and uses missing-data placeholders',()=>{const s=html(base);expect(s).toContain('批准方案');expect(s).toContain('暂无数据');expect(s).toContain('中风险');});
 it('separates approved status from execution and verification',()=>{const s=html({...base,status:'APPROVED',approvalStatus:'APPROVED',executionStatus:'QUEUED'});expect(s).toContain('安全校验并执行');expect(s).not.toContain('>批准方案<');expect(s).toContain('未验证');});
 it('archives completed decisions without control buttons',()=>{const s=html({...base,status:'COMPLETED',verificationStatus:'PASSED'});expect(s).not.toContain('>批准方案<');expect(s).not.toContain('安全校验并执行');expect(s).toContain('真实设备恢复');expect(s).toContain('未验证');});
 it('shows expired evidence and independent failures',()=>{const s=html({...base,status:'EXECUTION_FAILED',evidence_items:[{id:'e',source:'ROBOT',summary:'已过期',validity:'STALE',data:{},event_id:'E1'}]});expect(s).toContain('数据已过期');expect(s).toContain('重新分析');expect(s).not.toContain('>批准方案<');});
});
