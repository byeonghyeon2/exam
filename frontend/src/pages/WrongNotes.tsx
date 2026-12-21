import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Eye, RotateCcw, Trash2, X } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { endpoints } from '../api/queries';
import type { StudyHistory, StudyHistoryQuestionDetail } from '../types';
import { Empty, ErrorState, Loading, PageHeader } from '../components/common';
import { ExplanationCard } from './Study';

const PAGE_SIZE = 10;

function formatStudyTime(value: string) {
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
  return new Intl.DateTimeFormat('ko-KR', { timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(normalized));
}

function ReadOnlyQuestionDetailModal({ sessionId, questionId, onClose }: { sessionId: string; questionId: number; onClose: () => void }) {
  const detail = useQuery({ queryKey: ['study-history-question', sessionId, questionId], queryFn: () => endpoints.studyHistoryQuestion(sessionId, questionId) });
  const data: StudyHistoryQuestionDetail | undefined = detail.data;
  return <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="modal wrong-note-detail-modal" role="dialog" aria-modal="true" aria-labelledby="wrong-note-detail-title">
      <header className="wrong-note-detail-header"><div><span className="section-eyebrow">오답 다시 보기</span><h2 id="wrong-note-detail-title">오답 문제 상세</h2></div><button type="button" className="icon-button" aria-label="닫기" onClick={onClose}><X size={19} /></button></header>
      {detail.isLoading ? <Loading /> : detail.isError || !data ? <ErrorState error={detail.error ?? new Error('문제 정보를 불러오지 못했습니다.')} retry={() => void detail.refetch()} /> : <section className="question wrong-note-detail-question">
        <p className="question-en">{data.question.question_en}</p><h2>{data.question.question_ko}</h2>
        <fieldset disabled aria-label="읽기 전용 답안">{data.question.choices.map(choice => {
          const selected = data.selected_answers.includes(choice.id); const correct = data.correct_answers.includes(choice.id);
          return <label key={choice.id} className={`choice ${selected ? 'selected' : ''} ${correct ? 'correct' : ''} ${selected && !correct ? 'incorrect' : ''}`}><input type="checkbox" aria-label={choice.id} checked={selected || correct} readOnly disabled /><b>{choice.id}</b><span>{choice.text_ko}<small>{choice.text_en}</small></span>{correct && <em className="choice-status correct-status">정답</em>}{selected && !correct && <em className="choice-status incorrect-status">내 선택 · 오답</em>}</label>;
        })}</fieldset>
        {data.explanation_error && <p className="form-error" role="alert">{data.explanation_error.message}</p>}
        <div className="feedback danger" role="status"><div><b>내가 고른 답과 정답을 확인하세요.</b><p>{data.explanation?.core_reason ?? (data.explanation_error ? '해설을 관리자에게 검토 요청했습니다.' : '이 문제의 AI 해설은 아직 준비되지 않았습니다.')}</p></div></div>
        {data.explanation && <ExplanationCard explanation={data.explanation} question={data.question} selected={data.selected_answers} correctAnswers={data.correct_answers} />}
        <div className="actions"><button type="button" className="button secondary" onClick={onClose}>닫기</button></div>
      </section>}
    </section>
  </div>;
}

function HistoryCard({ history, index, total, isPending, retryingId, deletingId, onRetry, onDelete, onDetail }: { history: StudyHistory; index: number; total: number; isPending: boolean; retryingId?: string; deletingId?: string; onRetry: (sessionId: string) => void; onDelete: (sessionId: string) => void; onDetail: (sessionId: string, questionId: number) => void }) {
  return <section className="wrong-session-card"><header><div><span className={`badge ${history.wrong_count === 0 ? 'success' : ''}`}>{history.wrong_count === 0 ? '모두 맞힘' : history.certification_code}</span><h2>학습 기록 #{total - index}</h2><p>{history.certification_name} · {formatStudyTime(history.completed_at)}</p></div><div className="wrong-session-actions"><button className="button secondary delete-button" disabled={isPending} onClick={() => window.confirm('이 오답노트를 목록에서 삭제할까요?') && onDelete(history.session_id)}><Trash2 size={17} />{deletingId === history.session_id ? '삭제 중…' : '삭제'}</button>{history.wrong_count > 0 && <button className="button" disabled={isPending} onClick={() => onRetry(history.session_id)}><RotateCcw size={17} />{retryingId === history.session_id ? '준비 중…' : `${history.wrong_count}문제 다시 풀기`}</button>}</div></header><div className="session-metrics" aria-label="학습 결과 요약"><div><small>총 문제</small><b>{history.total_count}</b></div><div><small>정답</small><b>{history.correct_count}</b></div><div className="wrong-count"><small>오답</small><b>{history.wrong_count}</b></div></div>{history.wrong_questions.length > 0 && <details className="wrong-question-details"><summary>틀린 문제 보기 ({history.wrong_questions.length})</summary><ol>{history.wrong_questions.map(question => <li key={question.id}><div><b>{question.question_uid}</b><span>{question.question_ko}</span>{question.related_concepts && <small className="wrong-question-concepts">핵심 개념 · {question.related_concepts}</small>}</div><button type="button" className="button secondary wrong-note-detail-button" onClick={() => onDetail(history.session_id, question.id)}><Eye size={16} />상세 보기</button></li>)}</ol></details>}</section>;
}

export function WrongNotes() {
  const navigate = useNavigate(); const queryClient = useQueryClient(); const [page, setPage] = useState(1); const [detailTarget, setDetailTarget] = useState<{ sessionId: string; questionId: number } | null>(null);
  const query = useQuery({ queryKey: ['study-history'], queryFn: endpoints.studyHistory });
  const retry = useMutation({ mutationFn: endpoints.retryStudyHistory, onSuccess: session => navigate(`/study/${session.id}`) });
  const remove = useMutation({ mutationFn: endpoints.deleteStudyHistory, onSuccess: (_result, sessionId) => { queryClient.setQueryData(['study-history'], (current: typeof query.data) => current?.filter(history => history.session_id !== sessionId)); void queryClient.invalidateQueries({ queryKey: ['study-history'] }); } });
  const histories = query.data ?? [];
  const pageCount = Math.max(1, Math.ceil(histories.length / PAGE_SIZE));
  const visibleHistories = histories.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  useEffect(() => setPage(current => Math.min(current, pageCount)), [pageCount]);

  return <><PageHeader eyebrow="학습 기록" title="오답노트" description="한 번의 학습을 하나의 묶음으로 확인하고, 틀린 문제만 다시 풀어보세요." />{query.isLoading ? <Loading /> : query.isError ? <ErrorState error={query.error} retry={() => void query.refetch()} /> : !histories.length ? <Empty>완료한 학습에서 틀린 문제가 생기면 학습 묶음이 여기에 표시됩니다.</Empty> : <><div className="wrong-session-list">{visibleHistories.map((history, index) => <HistoryCard key={history.session_id} history={history} index={(page - 1) * PAGE_SIZE + index} total={histories.length} isPending={retry.isPending || remove.isPending} retryingId={retry.variables} deletingId={remove.variables} onRetry={retry.mutate} onDelete={remove.mutate} onDetail={(sessionId, questionId) => setDetailTarget({ sessionId, questionId })} />)}</div>{pageCount > 1 && <nav className="wrong-notes-pagination" aria-label="오답노트 페이지"><button className="button secondary" disabled={page === 1} onClick={() => setPage(value => value - 1)}><ChevronLeft size={17} />이전</button><span>{page} / {pageCount}</span><button className="button secondary" disabled={page === pageCount} onClick={() => setPage(value => value + 1)}>다음<ChevronRight size={17} /></button></nav>}</>}{(retry.isError || remove.isError) && <ErrorState error={retry.error ?? remove.error} />}{detailTarget && <ReadOnlyQuestionDetailModal sessionId={detailTarget.sessionId} questionId={detailTarget.questionId} onClose={() => setDetailTarget(null)} />}</>;
}
