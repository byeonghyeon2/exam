import {useMutation,useQuery} from '@tanstack/react-query';
import {useEffect,useState} from 'react';
import {endpoints} from '../api/queries';
import {pushSupport,subscribeAdminPush} from '../notifications/webPush';

export function AdminPushSettings(){
  const supported=pushSupport();
  const standalone=window.matchMedia?.('(display-mode: standalone)').matches??false;
  const [active,setActive]=useState(false);
  useEffect(()=>{let mounted=true;if(supported)void navigator.serviceWorker.ready.then(registration=>registration.pushManager.getSubscription()).then(subscription=>{if(mounted)setActive(Boolean(subscription))}).catch(()=>undefined);return()=>{mounted=false}},[supported]);
  const status=useQuery({queryKey:['admin-push-status'],queryFn:endpoints.adminPushStatus,enabled:supported,retry:false});
  const subscribe=useMutation({mutationFn:async()=>{
    if(!status.data?.ready||!status.data.public_key)throw new Error('서버 푸시 설정이 준비되지 않았습니다.');
    const subscription=await subscribeAdminPush(status.data.public_key);
    await endpoints.subscribeAdminPush(subscription.toJSON());setActive(true);
  }});
  const unsubscribe=useMutation({mutationFn:async()=>{
    const registration=await navigator.serviceWorker.ready;
    const subscription=await registration.pushManager.getSubscription();
    if(subscription){await endpoints.unsubscribeAdminPush(subscription.endpoint);await subscription.unsubscribe()}
    setActive(false);
  }});
  return <section className="admin-push-settings" aria-label="웹 푸시 설정"><h3>웹 / PWA 푸시</h3><p>{standalone?'설치된 앱에서 사용 중입니다.':'브라우저에서 사용 중입니다. iPhone/iPad는 홈 화면에 추가한 앱에서 알림을 설정해주세요.'}</p>{!supported?<p>이 환경은 웹 푸시를 지원하지 않습니다. 운영 알림함은 계속 사용할 수 있습니다.</p>:Notification.permission==='denied'?<p>알림이 차단되었습니다. 브라우저 또는 기기 설정에서 알림을 허용해주세요.</p>:<><p>{status.isError?'서버 푸시 상태를 확인하지 못했습니다.':status.isLoading?'푸시 설정 확인 중…':!status.data?.ready?'서버 푸시 설정이 준비되지 않았습니다.':active?'이 기기에 알림이 등록되었습니다.':'알림을 켜려면 아래 버튼을 눌러 권한을 허용하세요.'}</p><button disabled={!status.data?.ready||subscribe.isPending||unsubscribe.isPending} onClick={()=>subscribe.mutate()}>{subscribe.isPending?'등록 중…':'이 기기 알림 켜기'}</button><button disabled={subscribe.isPending||unsubscribe.isPending} onClick={()=>unsubscribe.mutate()}>이 기기 알림 끄기</button></>}{subscribe.isError&&<p role="alert">{subscribe.error.message}</p>}{unsubscribe.isError&&<p role="alert">알림 해제에 실패했습니다. 다시 시도해주세요.</p>}</section>;
}
