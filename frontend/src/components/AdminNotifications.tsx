import {useMutation,useQuery,useQueryClient} from '@tanstack/react-query';
import {AdminPushSettings} from './AdminPushSettings';
import {Bell} from 'lucide-react';
import {useState} from 'react';
import {endpoints} from '../api/queries';
import {useStudyExitGuard} from './StudyExitGuard';

// Mounted only for authenticated administrators by Layout; no browser push permission.
export function AdminNotifications(){
  const [open,setOpen]=useState(false);
  const [page,setPage]=useState(1);
  const client=useQueryClient();
  const {requestExit}=useStudyExitGuard();
  const notifications=useQuery({queryKey:['admin-notifications',page],queryFn:()=>endpoints.adminNotifications(page),refetchInterval:15_000});
  const read=useMutation({mutationFn:(id:number)=>endpoints.readAdminNotification(id),onSuccess:()=>client.invalidateQueries({queryKey:['admin-notifications']})});
  const count=notifications.data?.unread_count;
  return <div className="admin-notifications"><button className="theme" aria-label={`관리자 알림${count===undefined?'':` (읽지 않음 ${count}건)`}`} aria-expanded={open} onClick={()=>setOpen(value=>!value)}><Bell/>{Boolean(count)&&<span className="admin-notification-count">{count}</span>}{notifications.isError&&<span aria-label="알림 연결 오류">!</span>}</button>{open&&<div className="modal-backdrop"><section className="modal admin-notification-modal" role="dialog" aria-modal="true" aria-labelledby="admin-notification-title"><div className="section-title"><h2 id="admin-notification-title">운영 알림</h2><button aria-label="운영 알림 닫기" onClick={()=>setOpen(false)}>×</button></div>{notifications.isLoading?<p role="status">알림을 불러오는 중…</p>:notifications.isError?<div role="alert"><p>알림을 불러오지 못했습니다.</p><button onClick={()=>void notifications.refetch()}>다시 시도</button></div>:<>{notifications.data?.items.length===0?<p>운영 알림이 없습니다.</p>:notifications.data?.items.map(item=><article className={`admin-notification-item ${item.read_at?'read':'unread'}`} key={item.id}><h3>{item.title}</h3><p>{item.message}</p><small>{item.severity} · {item.occurrence_count}회 · {new Date(item.last_seen_at).toLocaleString('ko-KR')}</small><div className="actions">{!item.read_at&&<button disabled={read.isPending} onClick={()=>read.mutate(item.id)}>읽음 처리</button>}{item.question_id!==null&&<button onClick={()=>{setOpen(false);requestExit(`/admin/questions?question_id=${item.question_id}`)}}>문제 관리 열기</button>}</div></article>)}<nav className="question-review-pagination" aria-label="운영 알림 페이지"><button disabled={page===1} onClick={()=>setPage(value=>value-1)}>이전</button><span>{page} / {Math.max(1,Math.ceil((notifications.data?.total??0)/20))}</span><button disabled={page*20>=(notifications.data?.total??0)} onClick={()=>setPage(value=>value+1)}>다음</button></nav></>}<AdminPushSettings/>{read.isError&&<p role="alert">읽음 처리에 실패했습니다. 다시 시도해주세요.</p>}</section></div>}</div>;
}
