import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Check, CloudUpload, FileImage, LoaderCircle, RotateCcw, ScanFace, X } from 'lucide-react';
import { api, ApiError, isBrowserDemo, newId } from './api';
import { Modal } from './ui';
import type { Photo } from './types';

type Analysis = { status: string; faces: number; unknown: number; names: string[]; error?: string };
type Entry = { id: string; file: File; url?: string; state: 'waiting' | 'uploading' | 'success' | 'failed'; error?: string; retryable: boolean; photoId?: string; analysis?: Analysis };
const analysing = (entry: Entry) => !!entry.photoId && (!entry.analysis || ['pending', 'processing'].includes(entry.analysis.status));
const analysisOf = (photo: Photo): Analysis => ({ status: photo.analysis_status, faces: photo.face_count, unknown: photo.unknown_faces,
  names: photo.people.map(person => person.name), error: photo.analysis_error?.replace(/^[A-Z_]+:\s*/, '') });

function analysisText(analysis: Analysis) {
  if (analysis.status === 'failed') return `분석 실패${analysis.error ? ` · ${analysis.error}` : ''} · 사진에서 다시 분석할 수 있어요`;
  if (analysis.status !== 'completed') return 'Claude가 사진을 분석하는 중…';
  const parts = [analysis.faces ? `사람 ${analysis.faces}명` : '사람 없음'];
  if (analysis.names.length) parts.push(`${analysis.names.join('·')} 찾음`);
  if (analysis.unknown) parts.push(`이름 확인할 얼굴 ${analysis.unknown}명`);
  return `분석 완료 · ${parts.join(' · ')}`;
}
// A rejected file (wrong format, too big) fails the same way again; network and server hiccups are worth retrying.
const retryableError = (error: unknown) => !(error instanceof ApiError) || error.status >= 500 || [408, 429].includes(error.status);
const sendable = (entry: Entry) => entry.state === 'waiting' || (entry.state === 'failed' && entry.retryable);
const MAX_FILE_SIZE = 25 * 1024 * 1024;
// Windows Chrome often reports HEIC with an empty type, so the extension counts too.
const isHeic = (file: File) => /^image\/hei[cf]/i.test(file.type) || /\.hei[cf]$/i.test(file.name);
const ACCEPT = isBrowserDemo ? 'image/jpeg,image/png,.jpg,.jpeg,.png' : 'image/jpeg,image/png,.jpg,.jpeg,.png,image/heic,image/heif,.heic,.heif';
function typeError(file: File) {
  // Some systems report JPG as image/jpg or leave the type empty; the server checks the real format.
  if (['image/jpeg', 'image/jpg', 'image/pjpeg', 'image/png'].includes(file.type)) return undefined;
  if (!file.type && /\.(jpe?g|png)$/i.test(file.name)) return undefined;
  if (isHeic(file)) return isBrowserDemo ? '체험 모드에서는 HEIC를 열 수 없어요. 서버 앨범에서는 바로 올릴 수 있어요.' : undefined;
  return isBrowserDemo ? 'JPEG 또는 PNG만 지원해요.' : 'JPEG, PNG, HEIC만 지원해요.';
}

export default function Upload({ albumId, onClose }: { albumId: string; onClose: () => void }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [running, setRunning] = useState(false);
  const [drag, setDrag] = useState(false);
  const [message, setMessage] = useState('');
  const [confirmResume, setConfirmResume] = useState(false);
  const files = useRef<HTMLInputElement>(null);
  const client = useQueryClient();
  const entryRef = useRef(entries); entryRef.current = entries;
  const runningRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  const urls = useRef(new Set<string>());
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; controllerRef.current?.abort(); urls.current.forEach(url => URL.revokeObjectURL(url)); urls.current.clear(); };
  }, []);

  // Follow each saved photo until its first analysis finishes, while this window is open.
  const pendingIds = entries.filter(analysing).map(entry => entry.photoId!).join(',');
  useEffect(() => {
    if (!pendingIds) return;
    const timer = setInterval(async () => {
      const ids = pendingIds.split(',').slice(0, 12);
      const results = await Promise.all(ids.map(id => api<Photo>(`/photos/${id}`).catch(() => null)));
      if (!mounted.current) return;
      setEntries(current => current.map(entry => {
        const photo = results.find(result => result?.id === entry.photoId);
        return photo ? { ...entry, analysis: analysisOf(photo) } : entry;
      }));
      if (results.some(photo => photo && !['pending', 'processing'].includes(photo.analysis_status))) void client.invalidateQueries({ queryKey: ['photos'] });
    }, 2500);
    return () => clearInterval(timer);
  }, [pendingIds, client]);

  function add(list: FileList | File[] | null) {
    if (!list || runningRef.current) return;
    setMessage('');
    const fresh: Entry[] = Array.from(list).map(file => {
      const error = typeError(file) ?? (file.size > MAX_FILE_SIZE ? '파일당 최대 25MB까지 올릴 수 있어요.' : file.size === 0 ? '빈 파일이에요. 다른 사진을 선택해 주세요.' : undefined);
      // Most browsers can't draw HEIC; the server converts it, so the list shows an icon instead.
      const url = error || isHeic(file) ? undefined : URL.createObjectURL(file);
      if (url) urls.current.add(url);
      return { id: newId(), file, url, state: error ? 'failed' : 'waiting', error, retryable: !error };
    });
    setEntries(current => [...current, ...fresh]);
  }

  function update(id: string, data: Partial<Entry>) {
    if (mounted.current) setEntries(current => current.map(entry => entry.id === id ? { ...entry, ...data } : entry));
  }

  // Sends everything not saved yet: new photos, ones stopped midway and ones that failed for a temporary reason.
  async function upload() {
    if (runningRef.current) return;
    setConfirmResume(false);
    const queue = entryRef.current.filter(sendable);
    if (!queue.length) return;
    runningRef.current = true; setRunning(true); setMessage('');
    const controller = new AbortController(); controllerRef.current = controller;
    let cursor = 0;
    async function work() {
      while (cursor < queue.length && !controller.signal.aborted) {
        const entry = queue[cursor++];
        update(entry.id, { state: 'uploading', error: undefined });
        const data = new FormData(); data.append('file', entry.file); data.append('request_id', entry.id);
        try {
          const photo = await api<Photo>(`/albums/${albumId}/photos`, { method: 'POST', body: data, signal: controller.signal });
          update(entry.id, isBrowserDemo ? { state: 'success', retryable: false } : { state: 'success', retryable: false, photoId: photo.id, analysis: analysisOf(photo) });
        } catch (error) {
          update(entry.id, controller.signal.aborted ? { state: 'waiting', error: '전송을 멈췄어요. 다시 올려도 중복 저장되지 않아요.' } : { state: 'failed', error: (error as Error).message, retryable: retryableError(error) });
        }
      }
    }
    try { await Promise.all(Array.from({ length: Math.min(3, queue.length) }, work)); }
    finally {
      runningRef.current = false; controllerRef.current = null;
      if (mounted.current) { setRunning(false); if (controller.signal.aborted) setMessage('전송을 멈췄어요. 저장된 사진은 그대로 남고, 대기 중인 사진은 다시 올릴 수 있어요.'); }
      void client.invalidateQueries({ queryKey: ['photos'] });
      void client.invalidateQueries({ queryKey: ['albums'] });
      void client.invalidateQueries({ queryKey: ['album', albumId] });
      void client.invalidateQueries({ queryKey: ['board'] });
    }
  }

  function exclude(entry: Entry) {
    if (entry.url) { URL.revokeObjectURL(entry.url); urls.current.delete(entry.url); }
    setEntries(current => current.filter(item => item.id !== entry.id));
  }

  const successes = entries.filter(entry => entry.state === 'success').length;
  const pending = entries.filter(sendable).length;
  // Stopped or failed photos are only sent again after a confirmation, so a double tap on "전송 중단" can't resend them.
  const interrupted = entries.filter(entry => sendable(entry) && (entry.state === 'failed' || !!entry.error)).length;
  const percentage = entries.length ? Math.round(successes / entries.length * 100) : 0;
  const analysed = entries.filter(entry => entry.analysis && !analysing(entry)).length;
  const tracked = entries.filter(entry => entry.photoId).length;

  return <Modal title="사진 올리기" onClose={onClose} closeDisabled={running}>
    <div className={`drop-zone ${drag ? 'drag' : ''}`} onDragOver={event => { event.preventDefault(); if (!running) setDrag(true); }} onDragLeave={event => { if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDrag(false); }} onDrop={event => { event.preventDefault(); setDrag(false); add(event.dataTransfer.files); }}>
      <span className="upload-icon"><CloudUpload size={30}/></span><h3>여기에 사진을 놓아주세요</h3><p>{isBrowserDemo ? 'JPEG, PNG' : 'JPEG, PNG, HEIC'} · 파일당 최대 25MB</p>
      <button type="button" className="button primary" onClick={() => files.current?.click()} disabled={running}>내 기기에서 선택</button>
      <input ref={files} aria-label="업로드할 사진" type="file" accept={ACCEPT} multiple hidden disabled={running} onChange={event => { add(event.target.files); event.target.value = ''; }}/>
    </div>
    {entries.length > 0 && <>
      <div className="upload-progress" role="status"><span>총 {entries.length}장 중 {successes}장 저장 완료{tracked > 0 && ` · ${analysed}장 분석 완료`}</span><strong>{percentage}%</strong></div>
      <div className="progress-track" role="progressbar" aria-label="사진 저장 진행률" aria-valuemin={0} aria-valuemax={entries.length} aria-valuenow={successes}><i style={{ width: `${percentage}%` }}/></div>
      <div className="upload-list">{entries.map(entry => <div className="upload-entry" key={entry.id}>
        {entry.url ? <img src={entry.url} alt="" onError={event => { event.currentTarget.style.visibility = 'hidden'; }}/> : <FileImage size={34} aria-hidden="true"/>}
        <div><strong>{entry.file.name}</strong><small className={entry.state === 'failed' || entry.analysis?.status === 'failed' ? 'text-error' : ''}>{entry.error || (entry.analysis ? analysisText(entry.analysis) : ({ waiting: '업로드 대기 중', uploading: '안전하게 저장하는 중…', success: '저장 완료', failed: '업로드 실패' })[entry.state])}</small></div>
        {entry.state === 'uploading' ? <LoaderCircle className="spin" size={18} aria-label="업로드 중"/> : analysing(entry) ? <ScanFace className="pulse-icon" size={19} aria-label="분석 중"/> : entry.analysis?.status === 'failed' ? <AlertCircle className="text-error" size={19} aria-label="분석 실패"/> : entry.state === 'success' ? <Check className="text-green" size={20} aria-label={entry.analysis ? '분석 완료' : '저장 완료'}/> : <button aria-label={`${entry.file.name} 제외`} className="icon-button" disabled={running} onClick={() => exclude(entry)}><X size={17}/></button>}
      </div>)}</div>
    </>}
    {message && <p className="small-text muted" role="status">{message}</p>}
    <div className="panel-note"><FileImage size={16}/><span>한 번에 최대 3장씩 전송해요. 재시도해도 같은 사진이 중복 저장되지 않아요.{!isBrowserDemo && ' 저장된 사진은 바로 Claude가 분석해요. 창을 닫아도 분석은 계속돼요.'}</span></div>
    {confirmResume && !running ? <div className="upload-confirm" role="alertdialog" aria-label="다시 올리기 확인">
      <p><strong>멈추거나 실패한 사진 {interrupted}장{pending > interrupted ? `과 새 사진 ${pending - interrupted}장` : ''}을 다시 올릴까요?</strong><span>이미 저장된 사진은 다시 올려도 중복 저장되지 않아요.</span></p>
      <div><button className="button secondary" onClick={() => setConfirmResume(false)}>취소</button><button className="button primary" onClick={() => void upload()}><RotateCcw size={16}/>다시 올리기</button></div>
    </div> : <footer className="modal-footer">
      {running && <button className="button secondary" onClick={() => controllerRef.current?.abort()}>전송 중단</button>}
      {!running && successes > 0 && !pending && <button className="button secondary" onClick={onClose}>앨범에서 보기</button>}
      <button className="button primary" disabled={running || !pending} onClick={() => interrupted ? setConfirmResume(true) : void upload()}>{running ? <><LoaderCircle className="spin" size={17}/>올리는 중</> : interrupted ? <><RotateCcw size={17}/>남은 {pending}장 다시 올리기</> : <><CloudUpload size={17}/>사진 올리기</>}</button>
    </footer>}
  </Modal>;
}
