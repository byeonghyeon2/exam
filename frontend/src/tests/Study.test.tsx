import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { endpoints } from '../api/queries';
import { ApiError } from '../api/client';
import { StudyExitGuardContext } from '../components/StudyExitGuard';
import { Study } from '../pages/Study';
import { clearAnswerDraftsForTests, listSessionDrafts, saveAnswerDraft } from '../offline/answerDrafts';

const session = {
  id: 'session-1',
  certification_code: 'DEA-C01',
  mode: 'random',
  total_questions: 1,
  current_index: 0,
  question: {
    id: 10,
    question_uid: 'DEA-10',
    question_type: 'multiple_choice' as const,
    question_en: 'Question',
    question_ko: '문제입니다',
    required_answer_count: 1,
    choices: [
      { id: 'A', text_ko: '사용자 선택', text_en: 'Selected answer' },
      { id: 'B', text_ko: '다른 선택', text_en: 'Other answer' },
      { id: 'C', text_ko: '실제 정답', text_en: 'Correct answer' },
      { id: 'D', text_ko: '마지막 선택', text_en: 'Last answer' },
    ],
  },
};

function renderStudy(requestExit = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(['me'],{id:2,username:'learner',role:'user'});
  const view = render(
    <QueryClientProvider client={client}>
      <StudyExitGuardContext.Provider value={{setGuard:vi.fn(),requestExit}}><MemoryRouter initialEntries={['/study/session-1']}>
        <Routes>
          <Route path="/study/:id" element={<Study />} />
          <Route path="/wrong-notes" element={<h1>오답노트 화면</h1>} />
          <Route path="/" element={<h1>대시보드 화면</h1>} />
        </Routes>
      </MemoryRouter></StudyExitGuardContext.Provider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

function renderStudyRoute(route: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <StudyExitGuardContext.Provider value={{setGuard:vi.fn(),requestExit:vi.fn()}}>
        <MemoryRouter initialEntries={[route]}><Routes>
          <Route path="/study" element={<Study />} />
          <Route path="/study/:id" element={<Study />} />
          <Route path="/" element={<h1>대시보드 화면</h1>} />
        </Routes></MemoryRouter>
      </StudyExitGuardContext.Provider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  return clearAnswerDraftsForTests();
});

describe('Study', () => {
  it('restores an unsubmitted selection after an abnormal close',async()=>{
    await saveAnswerDraft({userId:2,kind:'study',sessionId:'session-1',questionId:10,selectedAnswers:['B'],currentIndex:0,pending:true});
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    renderStudy();
    const restored=await screen.findByRole('radio',{name:/다른 선택/});
    await waitFor(()=>expect(restored).toBeChecked());
  });

  it('creates an all-domain study from query options and navigates to its session', async () => {
    const create = vi.spyOn(endpoints, 'createStudy').mockResolvedValue({ ...session, id: 'created-session' });
    vi.spyOn(endpoints, 'study').mockResolvedValue({ ...session, id: 'created-session' });
    renderStudyRoute('/study?cert=SAA-C03&domain=D1&all=true');
    expect(await screen.findByText('문제입니다')).toBeInTheDocument();
    expect(create).toHaveBeenCalledWith({
      certification_code: 'SAA-C03', domain_code: 'D1', mode: 'random', question_count: null,
    });
  });

  it('shows session creation loading and retryable creation failures', async () => {
    let rejectCreate!: (error: Error) => void;
    vi.spyOn(endpoints, 'createStudy').mockImplementation(
      () => new Promise((_resolve, reject) => { rejectCreate = reject; }),
    );
    renderStudyRoute('/study');
    expect(screen.getByRole('status')).toHaveTextContent('학습 세션을 준비하는 중');
    await waitFor(() => expect(endpoints.createStudy).toHaveBeenCalled());
    rejectCreate(new Error('학습 생성 실패'));
    expect(await screen.findByRole('alert')).toHaveTextContent('학습 생성 실패');
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }));
    expect(endpoints.createStudy).toHaveBeenCalledTimes(2);
  });

  it('shows an ordinary session loading failure as a retryable error', async () => {
    vi.spyOn(endpoints, 'study').mockRejectedValue(new Error('학습 조회 실패'));
    renderStudy();
    expect(await screen.findByRole('alert')).toHaveTextContent('학습 조회 실패');
  });
  it('allows a single answer to be deselected before grading', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    const user = userEvent.setup();
    renderStudy();

    const answer = await screen.findByRole('radio', { name: /사용자 선택/ });
    await user.click(answer);
    expect(answer).toBeChecked();
    expect(answer.closest('label')).toHaveClass('selected');
    await user.click(answer);
    expect(answer).not.toBeChecked();
    expect(answer.closest('label')).not.toHaveClass('selected');
    expect(screen.getByRole('button', { name: '정답 확인' })).toBeDisabled();
  });

  it('replays a failed study draft after the backend recovers while the browser stays online',async()=>{
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    const saveDraft=vi.spyOn(endpoints,'saveStudyDraft')
      .mockRejectedValueOnce(new Error('network unavailable'))
      .mockResolvedValueOnce(undefined);
    const intervals=vi.spyOn(window,'setInterval');
    const user=userEvent.setup();
    renderStudy();

    await user.click(await screen.findByRole('radio',{name:/사용자 선택/}));
    await waitFor(()=>expect(saveDraft).toHaveBeenCalledTimes(1));
    await waitFor(async()=>expect((await listSessionDrafts(2,'study','session-1'))[0]).toMatchObject({selectedAnswers:['A'],pending:true}));
    expect(screen.getByRole('status',{name:'답안 저장 상태'})).toHaveTextContent('임시 보관');

    const retry=intervals.mock.calls.find(([,delay])=>delay===15_000)?.[0];
    expect(typeof retry).toBe('function');
    if(typeof retry==='function')retry();
    await waitFor(()=>expect(saveDraft).toHaveBeenCalledTimes(2));
    await waitFor(async()=>expect((await listSessionDrafts(2,'study','session-1'))[0]).toMatchObject({selectedAnswers:['A'],pending:false}));
    expect(screen.queryByRole('status',{name:'답안 저장 상태'})).not.toBeInTheDocument();
  });

  it('serializes rapid answer changes so the newest server draft cannot be overwritten',async()=>{
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    let releaseFirst!:()=>void;
    const saveDraft=vi.spyOn(endpoints,'saveStudyDraft')
      .mockImplementationOnce(()=>new Promise<void>(resolve=>{releaseFirst=resolve}))
      .mockResolvedValueOnce(undefined);
    const user=userEvent.setup();
    renderStudy();

    await user.click(await screen.findByRole('radio',{name:/사용자 선택/}));
    await waitFor(()=>expect(saveDraft).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('radio',{name:/다른 선택/}));
    expect(saveDraft).toHaveBeenCalledTimes(1);

    releaseFirst();
    await waitFor(()=>expect(saveDraft).toHaveBeenCalledTimes(2));
    expect(saveDraft.mock.calls.map(call=>call[2])).toEqual([['A'],['B']]);
  });

  it('opens the shared three-choice exit flow from the study exit button', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    const requestExit = vi.fn();
    const user = userEvent.setup();
    renderStudy(requestExit);

    await user.click(await screen.findByRole('button', { name: '학습 나가기' }));
    expect(requestExit).toHaveBeenCalledWith('/');
  });

  it('warns before refresh or closing an active study page', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    renderStudy();
    await screen.findByRole('button', { name: '학습 나가기' });
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });

  it('intercepts browser back navigation while a study is active', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    const requestExit = vi.fn();
    renderStudy(requestExit);
    await screen.findByRole('button', { name: '학습 나가기' });
    window.dispatchEvent(new PopStateEvent('popstate'));
    expect(requestExit).toHaveBeenCalledWith('/');
  });

  it('offers final result organization when every question is answered but not finalized', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue({ ...session, current_index: 1, question: undefined });
    vi.spyOn(endpoints, 'completeStudy').mockResolvedValue({
      total_questions: 1, answered_count: 1, correct_count: 1, wrong_count: 0, finalized: true,
    });
    renderStudy();
    expect(await screen.findByText('모든 문제를 풀었습니다')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '학습 결과 정리' })).toBeInTheDocument();
  });

  it('supports selecting, deselecting, and limiting multiple-response answers', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue({
      ...session,
      question: { ...session.question, question_type: 'multiple_response' as const, required_answer_count: 2 },
    });
    renderStudy();
    const user = userEvent.setup();
    const first = await screen.findByRole('checkbox', { name: /사용자 선택/ });
    const second = screen.getByRole('checkbox', { name: /다른 선택/ });
    const third = screen.getByRole('checkbox', { name: /실제 정답/ });
    await user.click(first);
    expect(screen.getByRole('button',{name:'정답 확인'})).toBeDisabled();
    await user.click(second);
    expect(screen.getByRole('button',{name:'정답 확인'})).toBeEnabled();
    await user.click(third);
    expect(third).not.toBeChecked();
    await user.click(first);
    expect(screen.getByRole('button',{name:'정답 확인'})).toBeDisabled();
    expect(first).not.toBeChecked();
    await user.click(third);
    expect(third).toBeChecked();
  });

  it('explains an invalid completed-session revisit and replaces it with the dashboard', async () => {
    vi.spyOn(endpoints, 'study').mockRejectedValue(new ApiError('Study session is no longer active', 409));
    const user = userEvent.setup();
    renderStudy();

    expect(await screen.findByRole('dialog', { name: '잘못된 접근입니다.' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '확인' }));
    expect(await screen.findByRole('heading', { name: '대시보드 화면' })).toBeInTheDocument();
  });

  it('scrolls the next study and retry question to the top', async () => {
    const nextSession = { ...session, total_questions: 2, current_index: 1, question: { ...session.question, id: 11, question_uid: 'DEA-11' } };
    vi.spyOn(endpoints, 'study').mockResolvedValueOnce({ ...session, total_questions: 2 }).mockResolvedValueOnce(nextSession);
    vi.spyOn(endpoints, 'submitStudy').mockResolvedValue({ is_correct: true, correct_answers: ['A'] });
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    const user = userEvent.setup();
    renderStudy();

    await screen.findByText('문제입니다');
    scrollIntoView.mockClear();
    await user.click(screen.getByRole('radio', { name: /사용자 선택/ }));
    await user.click(screen.getByRole('button', { name: '정답 확인' }));
    await user.click(await screen.findByRole('button', { name: '다음 문제' }));
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' });
  });
  it('keeps the wrong selection and visually reveals the correct answer', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    vi.spyOn(endpoints, 'submitStudy').mockResolvedValue({
      is_correct: false,
      correct_answers: ['C'],
    });
    const user = userEvent.setup();
    renderStudy();

    const selectedAnswer = await screen.findByRole('radio', { name: /사용자 선택/ });
    const correctAnswer = screen.getByRole('radio', { name: /실제 정답/ });
    await user.click(selectedAnswer);
    await user.click(screen.getByRole('button', { name: '정답 확인' }));

    expect(await screen.findByText('내 선택 · 오답')).toBeInTheDocument();
    expect(screen.getByText('정답')).toBeInTheDocument();
    expect(selectedAnswer).toBeChecked();
    expect(correctAnswer).not.toBeChecked();
    expect(selectedAnswer.closest('label')).toHaveClass('incorrect');
    expect(correctAnswer.closest('label')).toHaveClass('correct');
  });

  it('does not offer paid retries when explanation generation requires review', async () => {
    vi.spyOn(endpoints,'explanation').mockRejectedValue(new ApiError('Not found',404));
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    vi.spyOn(endpoints,'submitStudy').mockResolvedValue({is_correct:false,correct_answers:['C']});
    const generate=vi.spyOn(endpoints,'generateExplanation').mockRejectedValue(new ApiError('관리자 검토가 필요합니다.',409,{detail:{code:'EXPLANATION_REVIEW_REQUIRED',message:'관리자 검토가 필요합니다.'}}));
    const user=userEvent.setup();
    renderStudy();
    await user.click(await screen.findByRole('radio',{name:/사용자 선택/}));
    await user.click(screen.getByRole('button',{name:'정답 확인'}));
    await user.click(await screen.findByRole('button',{name:'AI 해설'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('정답 검토가 필요한 문제입니다.');
    expect(screen.queryByRole('button',{name:'다시 시도'})).not.toBeInTheDocument();
    expect(screen.getByRole('button',{name:'AI 해설'})).toBeDisabled();
    expect(screen.getByRole('button',{name:/다음 문제|학습 결과 보기/})).toBeEnabled();
    expect(generate).toHaveBeenCalledTimes(1);
  });

  it('generates and displays an AI explanation after grading', async () => {
    vi.spyOn(endpoints,'explanation').mockRejectedValue(new ApiError('Not found',404));
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    vi.spyOn(endpoints, 'submitStudy').mockResolvedValue({ is_correct: false, correct_answers: ['C'] });
    const generatedExplanation = {
      correct_answer_summary: 'C가 검증된 정답입니다.',
      core_reason: 'C만 요구사항을 충족합니다.',
      keywords_json: ['AWS', '데이터'],
      choice_analysis_json: { A: 'A는 다른 기능을 설명합니다.', B: 'B는 조건이 부족합니다.', C: 'C가 요구사항에 맞습니다.', D: 'D는 반대 기능입니다.' },
      related_concepts: '관련 개념', exam_traps: '서비스 이름을 구분합니다.', memory_summary: '요구사항과 기능을 연결합니다.',
    };
    let finishGeneration!: (value: typeof generatedExplanation) => void;
    const generation = new Promise<typeof generatedExplanation>(resolve => { finishGeneration = resolve; });
    const generate = vi.spyOn(endpoints, 'generateExplanation').mockReturnValue(generation);
    const user = userEvent.setup();
    renderStudy();

    await user.click(await screen.findByRole('radio', { name: /사용자 선택/ }));
    await user.click(screen.getByRole('button', { name: '정답 확인' }));
    await user.click(await screen.findByRole('button', { name: 'AI 해설' }));

    await waitFor(()=>expect(generate).toHaveBeenCalledWith(10));
    expect(generate).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alertdialog')).toHaveTextContent('AI 해설 생성 중입니다.');
    expect(document.body).toHaveStyle({ overflow: 'hidden' });
    finishGeneration(generatedExplanation);
    expect(await screen.findByRole('heading', { name: 'AI 해설' })).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(document.body).not.toHaveStyle({ overflow: 'hidden' });
    expect(screen.getByText('C만 요구사항을 충족합니다.')).toBeInTheDocument();
    expect(screen.getByText('A는 다른 기능을 설명합니다.')).toBeInTheDocument();
    expect(screen.getByText('내가 고른 오답')).toBeInTheDocument();
  });

  it.each([200,404,503,401])('looks up stored explanations before generation (GET %s)',async(status)=>{
    const stored={correct_answer_summary:'저장된 정답',core_reason:'저장된 이유',keywords_json:[],choice_analysis_json:{A:'설명'},related_concepts:'개념',exam_traps:'주의',memory_summary:'암기'};
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    vi.spyOn(endpoints,'submitStudy').mockResolvedValue({is_correct:false,correct_answers:['C'],explanation:{core_reason:'부분 해설'}});
    let resolveLookup!:(value:typeof stored)=>void;
    let rejectLookup!:(error:Error)=>void;
    const lookup=vi.spyOn(endpoints,'explanation').mockReturnValue(new Promise((resolve,reject)=>{resolveLookup=resolve;rejectLookup=reject}));
    const generate=vi.spyOn(endpoints,'generateExplanation').mockResolvedValue(stored);
    const user=userEvent.setup();
    renderStudy();
    await user.click(await screen.findByRole('radio',{name:/사용자 선택/}));
    await user.click(screen.getByRole('button',{name:'정답 확인'}));
    await user.click(await screen.findByRole('button',{name:'AI 해설'}));
    expect(lookup).toHaveBeenCalledWith(10);
    expect(screen.getByRole('alertdialog')).toHaveTextContent('저장된 해설 확인 중입니다.');
    expect(screen.queryByText('AI 해설 생성 중입니다.')).not.toBeInTheDocument();
    expect(generate).not.toHaveBeenCalled();
    if(status===200)resolveLookup(stored);else rejectLookup(new ApiError('Lookup failed',status));
    if(status===200||status===404){
      expect(await screen.findByRole('heading',{name:'AI 해설'})).toBeInTheDocument();
      expect(screen.getByRole('button',{name:'해설 보기 완료'})).toBeDisabled();
    }else expect(await screen.findByRole('alert')).toHaveTextContent('Lookup failed');
    expect(generate).toHaveBeenCalledTimes(status===404?1:0);
  });

  it('displays a complete submission explanation without lookup or generation',async()=>{
    const stored={correct_answer_summary:'기존 해설 정답',core_reason:'기존 해설 이유',keywords_json:[],choice_analysis_json:{A:'기존 선택지 설명'},related_concepts:'개념',exam_traps:'주의',memory_summary:'암기'};
    vi.spyOn(endpoints,'study').mockResolvedValue(session);
    vi.spyOn(endpoints,'submitStudy').mockResolvedValue({is_correct:false,correct_answers:['C'],explanation:stored});
    const lookup=vi.spyOn(endpoints,'explanation');
    const generate=vi.spyOn(endpoints,'generateExplanation');
    const user=userEvent.setup();
    renderStudy();
    await user.click(await screen.findByRole('radio',{name:/사용자 선택/}));
    await user.click(screen.getByRole('button',{name:'정답 확인'}));
    expect(await screen.findByRole('heading',{name:'AI 해설'})).toBeInTheDocument();
    expect(screen.getByRole('button',{name:'해설 보기 완료'})).toBeDisabled();
    expect(lookup).not.toHaveBeenCalled();
    expect(generate).not.toHaveBeenCalled();
  });

  it('submits a typed problem report from the modal', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue(session);
    const report = vi.spyOn(endpoints, 'reportQuestion').mockResolvedValue({ id: 7 });
    const user = userEvent.setup();
    renderStudy();

    await user.click(await screen.findByRole('button', { name: '문제 신고' }));
    expect(screen.getByRole('dialog', { name: '문제 신고' })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('신고 유형'), 'wrong_answer');
    await user.type(screen.getByLabelText('신고 내용'), '정답이 이상한 것 같음');
    await user.click(screen.getByRole('button', { name: '신고 등록' }));

    expect(report).toHaveBeenCalledWith(10, {
      report_type: 'wrong_answer',
      description: '정답이 이상한 것 같음',
    });
    expect(await screen.findByRole('heading', { name: '신고가 접수되었습니다' })).toBeInTheDocument();
  });

  it('finalizes wrong notes in a batch and shows the study summary', async () => {
    vi.spyOn(endpoints, 'study')
      .mockResolvedValueOnce(session)
      .mockResolvedValueOnce({
        ...session,
        current_index: 1,
        question: undefined,
        summary: {
          total_questions: 1,
          answered_count: 1,
          correct_count: 0,
          wrong_count: 1,
          finalized: true,
        },
      });
    vi.spyOn(endpoints, 'submitStudy').mockResolvedValue({
      is_correct: false,
      correct_answers: ['C'],
    });
    const complete = vi.spyOn(endpoints, 'completeStudy').mockResolvedValue({
      total_questions: 1,
      answered_count: 1,
      correct_count: 0,
      wrong_count: 1,
      finalized: true,
    });
    const user = userEvent.setup();
    renderStudy();

    await user.click(await screen.findByRole('radio', { name: /사용자 선택/ }));
    await user.click(screen.getByRole('button', { name: '정답 확인' }));
    await user.click(await screen.findByRole('button', { name: '학습 결과 보기' }));

    expect(complete).toHaveBeenCalledWith('session-1');
    expect(await screen.findByText('학습을 완료했습니다')).toBeInTheDocument();
    expect(screen.getByText('총 풀이')).toBeInTheDocument();
    expect(screen.getByText('오답')).toBeInTheDocument();
    expect(screen.getByText(/틀린 문제 1개가 오답 노트에 한 번에 반영/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '오답노트로 돌아가기' })).not.toBeInTheDocument();
  });

  it('returns to a refreshed wrong-note list after mastering every retry question', async () => {
    vi.spyOn(endpoints, 'study').mockResolvedValue({
      ...session,
      retry_of_session_id: 'wrong-note-session',
      current_index: 1,
      question: undefined,
      summary: {
        total_questions: 1,
        answered_count: 1,
        correct_count: 1,
        wrong_count: 0,
        finalized: true,
      },
    });
    const user = userEvent.setup();
    const { client } = renderStudy();
    const invalidate = vi.spyOn(client, 'invalidateQueries');

    await user.click(await screen.findByRole('button', { name: '오답노트로 돌아가기' }));

    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['study-history'], refetchType: 'all' });
    expect(await screen.findByRole('heading', { name: '오답노트 화면' })).toBeInTheDocument();
  });
});
