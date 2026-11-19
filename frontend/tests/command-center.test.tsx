import { describe,it,expect,vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
vi.mock('../src/services/squads',()=>({squadRequest:vi.fn()}));
import { LeaderCommandCenter } from '../src/components/panels/LeaderCommandCenter';
describe('command center initial states',()=>{
 it('shows loading with no fabricated counts or decisions',()=>{
  const html=renderToStaticMarkup(<LeaderCommandCenter online runId="run1" stale={false} onSquad={vi.fn()} onRobot={vi.fn()}/>);
  expect(html).toContain('全局运行态势'); expect(html).toContain('正在获取');
  expect(html).toContain('暂无决策事项');expect(html).not.toContain('R08');
 });
 it('disables execution offline',()=>{
  const html=renderToStaticMarkup(<LeaderCommandCenter online={false} runId={null} stale onSquad={vi.fn()} onRobot={vi.fn()}/>);
  expect(html).toContain('后端未连接');expect(html).toMatch(/disabled=""[^>]*>发送/);
 });
});
