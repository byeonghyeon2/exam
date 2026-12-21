import {afterEach,expect,it,vi} from 'vitest';
import {subscribeAdminPush,pushSupport} from '../notifications/webPush';
import serviceWorker from '../../public/service-worker.js?raw';
afterEach(()=>vi.unstubAllGlobals());
it('does not request permission when unsupported',async()=>{
  expect(pushSupport()).toBe(false);
  await expect(subscribeAdminPush('key')).rejects.toThrow('지원하지');
});
it('does not request permission again after denial',async()=>{
  const requestPermission=vi.fn();
  vi.stubGlobal('isSecureContext',true);
  vi.stubGlobal('PushManager',class {});
  vi.stubGlobal('Notification',{permission:'denied',requestPermission});
  Object.defineProperty(navigator,'serviceWorker',{value:{ready:Promise.resolve({})},configurable:true});
  await expect(subscribeAdminPush('key')).rejects.toThrow('차단');
  expect(requestPermission).not.toHaveBeenCalled();
  Reflect.deleteProperty(navigator,'serviceWorker');
});
it('subscribes with visible notifications and server public key after a user permits it',async()=>{
  const subscribe=vi.fn().mockResolvedValue({endpoint:'https://push.example.test'});
  const requestPermission=vi.fn().mockResolvedValue('granted');
  vi.stubGlobal('isSecureContext',true);
  vi.stubGlobal('PushManager',class {});
  vi.stubGlobal('Notification',{permission:'default',requestPermission});
  Object.defineProperty(navigator,'serviceWorker',{value:{ready:Promise.resolve({pushManager:{getSubscription:async()=>null,subscribe}})},configurable:true});
  await subscribeAdminPush('AQID');
  expect(requestPermission).toHaveBeenCalledOnce();
  expect(subscribe).toHaveBeenCalledWith({userVisibleOnly:true,applicationServerKey:new Uint8Array([1,2,3])});
  Reflect.deleteProperty(navigator,'serviceWorker');
});
it('keeps worker notification contents generic and ignores payload destinations',()=>{
  expect(serviceWorker).toContain("self.addEventListener('push'");
  expect(serviceWorker).toContain("new URL('/admin/questions', self.location.origin)");
  expect(serviceWorker).not.toContain('event.data');
  expect(serviceWorker).toContain("self.addEventListener('fetch'");
});
