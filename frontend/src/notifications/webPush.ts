export function pushSupport(){return Boolean(window.isSecureContext&&'serviceWorker'in navigator&&'PushManager'in window&&'Notification'in window)}
export async function subscribeAdminPush(publicKey:string):Promise<PushSubscription>{
  if(!pushSupport())throw new Error('이 환경은 웹 푸시를 지원하지 않습니다.');
  if(Notification.permission==='denied')throw new Error('알림이 차단되었습니다. 브라우저 설정에서 허용해주세요.');
  // Called only from an explicit administrator button click.
  const permission=Notification.permission==='granted'?'granted':await Notification.requestPermission();
  if(permission!=='granted')throw new Error('알림 권한이 허용되지 않았습니다.');
  const registration=await navigator.serviceWorker.ready;
  const previous=await registration.pushManager.getSubscription();
  if(previous)return previous;
  const binary=atob(publicKey.replace(/-/g,'+').replace(/_/g,'/'));
  const key=Uint8Array.from(binary,value=>value.charCodeAt(0));
  return registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
}
