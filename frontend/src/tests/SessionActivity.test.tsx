import { act, cleanup, fireEvent, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { endpoints } from '../api/queries';
import { ApiError } from '../api/client';
import {
  SESSION_EXPIRED_EVENT,
  SESSION_HEARTBEAT_MS,
  SESSION_IDLE_MS,
  SessionActivity,
} from '../components/SessionActivity';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
});

describe('SessionActivity', () => {
  it.each(['pointermove', 'mousemove', 'wheel', 'touchmove', 'input', 'scroll'])('counts %s in a nested non-bubbling study area as activity', async eventName => {
    vi.useFakeTimers();
    vi.spyOn(endpoints, 'sessionActivity').mockResolvedValue();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    const view = render(<><SessionActivity /><div data-testid="study-scroll"><input /></div></>);
    const area = view.getByTestId('study-scroll');
    act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 60_000); });
    fireEvent(area, new Event(eventName, { bubbles: false }));
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(expired).not.toHaveBeenCalled();
    expect(endpoints.sessionActivity).toHaveBeenCalled();
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('keeps activity alive for over an hour, then expires thirty minutes after the final interaction', async () => {
    vi.useFakeTimers();
    const heartbeat = vi.spyOn(endpoints, 'sessionActivity').mockResolvedValue();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    render(<SessionActivity />);
    for (let minute = 0; minute < 65; minute++) {
      fireEvent(document, new Event('pointermove'));
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    }
    expect(heartbeat.mock.calls.length).toBeGreaterThanOrEqual(60);
    expect(expired).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_IDLE_MS - 60_000 - 1); });
    expect(expired).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('does not revive an idle session when an overdue timer has not run after sleep', () => {
    vi.useFakeTimers();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    render(<SessionActivity />);
    vi.setSystemTime(Date.now() + SESSION_IDLE_MS + 1);
    fireEvent.pointerDown(document);
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('expires only after thirty minutes without user activity', () => {
    vi.useFakeTimers();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    render(<SessionActivity />);

    act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1); });
    expect(expired).not.toHaveBeenCalled();
    fireEvent.pointerDown(document);
    act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1); });
    expect(expired).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1); });
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('refreshes the same server session with the measured idle time', async () => {
    vi.useFakeTimers();
    vi.spyOn(endpoints, 'sessionActivity').mockResolvedValue();
    render(<SessionActivity />);

    act(() => { vi.advanceTimersByTime(30_000); });
    fireEvent.keyDown(document, { key: 'ArrowDown' });
    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_HEARTBEAT_MS - 30_000); });

    expect(endpoints.sessionActivity).toHaveBeenCalledWith(30);
  });

  it('does not treat background events as activity', () => {
    vi.useFakeTimers();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    const heartbeat = vi.spyOn(endpoints, 'sessionActivity').mockResolvedValue();
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    render(<SessionActivity />);
    fireEvent.touchStart(document);
    fireEvent(document, new Event('pointermove'));
    fireEvent(document, new Event('wheel'));
    fireEvent(document, new Event('input'));
    act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS); });
    expect(expired).toHaveBeenCalledTimes(1);
    expect(heartbeat).not.toHaveBeenCalled();

    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('retries temporary failures but expires when the server rejects the session', async () => {
    vi.useFakeTimers();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    const heartbeat = vi.spyOn(endpoints, 'sessionActivity')
      .mockRejectedValueOnce(new Error('DB 연결 실패'))
      .mockRejectedValueOnce(new ApiError('로그인이 필요합니다', 401));
    render(<SessionActivity />);

    fireEvent.scroll(document);
    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_HEARTBEAT_MS); });
    expect(heartbeat).toHaveBeenCalledTimes(1);
    expect(expired).not.toHaveBeenCalled();
    fireEvent.pointerDown(document);
    await act(async () => { await Promise.resolve(); });
    expect(heartbeat).toHaveBeenCalledTimes(2);
    expect(expired).toHaveBeenCalledTimes(1);
    expect(expired.mock.calls[0]?.[0]).toMatchObject({detail:{reason:'invalidated'}});

    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('flushes pending activity when hidden and checks elapsed time when visible again', async () => {
    vi.useFakeTimers();
    const heartbeat = vi.spyOn(endpoints, 'sessionActivity').mockResolvedValue();
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    render(<SessionActivity />);
    fireEvent.pointerDown(document);

    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => { await Promise.resolve(); });
    expect(heartbeat).toHaveBeenCalledWith(0);

    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    fireEvent(document, new Event('visibilitychange'));
    expect(expired).not.toHaveBeenCalled();
    vi.setSystemTime(Date.now() + SESSION_IDLE_MS);
    fireEvent(document, new Event('visibilitychange'));
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it('expires instead of refreshing when a pending activity has already become idle', async () => {
    vi.useFakeTimers();
    const heartbeat = vi.spyOn(endpoints, 'sessionActivity').mockRejectedValue(new Error('DB 연결 실패'));
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    render(<SessionActivity />);
    fireEvent.scroll(document);

    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_IDLE_MS); });

    expect(heartbeat).toHaveBeenCalled();
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });
});
