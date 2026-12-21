import {QueryClient,QueryClientProvider} from '@tanstack/react-query';
import {render,screen,waitFor,cleanup} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {afterEach,expect,it,vi} from 'vitest';
import {endpoints} from '../api/queries';
import {AdminNotifications} from '../components/AdminNotifications';
import {StudyExitGuardContext} from '../components/StudyExitGuard';
afterEach(()=>{cleanup();vi.restoreAllMocks()});
it('shows unread incidents and routes through the navigation guard',async()=>{
  vi.spyOn(endpoints,'adminNotifications').mockResolvedValue({items:[{id:1,kind:'review',severity:'warning',title:'문항 오류',message:'검토 필요',question_id:149,occurrence_count:2,first_seen_at:'2026-08-01',last_seen_at:'2026-08-02',read_at:null}],total:1,unread_count:1,page:1,page_size:20});
  vi.spyOn(endpoints,'readAdminNotification').mockResolvedValue();
  const requestExit=vi.fn();
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><StudyExitGuardContext.Provider value={{requestExit,setGuard:vi.fn()}}><AdminNotifications/></StudyExitGuardContext.Provider></QueryClientProvider>);
  await userEvent.click(await screen.findByRole('button',{name:'관리자 알림 (읽지 않음 1건)'}));
  expect(await screen.findByText('문항 오류')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button',{name:'읽음 처리'}));
  await waitFor(()=>expect(endpoints.readAdminNotification).toHaveBeenCalledWith(1));
  await userEvent.click(screen.getByRole('button',{name:'문제 관리 열기'}));
  expect(requestExit).toHaveBeenCalledWith('/admin/questions?question_id=149');
});
it('shows isolated loading failures and retry',async()=>{
  vi.spyOn(endpoints,'adminNotifications').mockRejectedValue(new Error('연결 실패'));
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><StudyExitGuardContext.Provider value={{requestExit:vi.fn(),setGuard:vi.fn()}}><AdminNotifications/></StudyExitGuardContext.Provider></QueryClientProvider>);
  await userEvent.click(screen.getByRole('button',{name:/관리자 알림/}));
  expect(await screen.findByRole('alert')).toHaveTextContent('알림을 불러오지 못했습니다.');
  expect(screen.getByRole('button',{name:'다시 시도'})).toBeInTheDocument();
});
