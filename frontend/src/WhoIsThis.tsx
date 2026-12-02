import { useState } from 'react';
import { UserPlus, UserX } from 'lucide-react';
import { Avatar } from './ui';
import type { Album, Face, Photo } from './types';

export type FaceLabel = { person_id: string } | { name: string } | { ignore: true };

// Show the face region of the display image without making a new file.
function faceStyle(url: string, box: Face['box']) {
  const pad = Math.max(box.width, box.height) * 0.3;
  const left = Math.max(0, box.left - pad), top = Math.max(0, box.top - pad);
  const width = Math.min(1 - left, box.width + pad * 2), height = Math.min(1 - top, box.height + pad * 2);
  const pos = (start: number, size: number) => (size >= 1 ? 0 : (start / (1 - size)) * 100);
  return {
    backgroundImage: `url("${url}")`,
    backgroundSize: `${100 / width}% ${100 / height}%`,
    backgroundPosition: `${pos(left, width)}% ${pos(top, height)}%`,
  };
}

export default function WhoIsThis({ photo, album, busy, onLabel }: {
  photo: Photo; album: Album; busy: boolean; onLabel: (index: number, label: FaceLabel, success: string) => void;
}) {
  const [names, setNames] = useState<Record<number, string>>({});
  const faces = (photo.faces || []).map((face, index) => ({ face, index }));
  const unknown = faces.filter(({ face }) => !face.person_id && !face.ignored);
  if (!unknown.length) return null;
  const taken = new Set(faces.map(({ face }) => face.person_id).filter(Boolean));
  return <section className="who-is-this" aria-label="이 사람은 누구예요?">
    <h3>이 사람은 누구예요? <span>{unknown.length}명</span></h3>
    <p className="editor-help">Claude가 사진에서 찾은 사람이에요. 누구인지 고르거나 새 이름을 적어 주세요. 처음 적은 이름은 앨범 인물로 저장돼요.</p>
    {unknown.map(({ face, index }) => <article className="who-card" key={index}>
      <div className="who-face" role="img" aria-label={face.description || `${index + 1}번째 사람`} style={faceStyle(photo.display_url, face.box)}/>
      <div className="who-body">
        <small>{face.description || `${index + 1}번째 사람`}</small>
        {album.people.some(person => !taken.has(person.id)) && <div className="who-chips">{album.people.filter(person => !taken.has(person.id)).map(person =>
          <button key={person.id} disabled={busy} onClick={() => onLabel(index, { person_id: person.id }, `${person.name}님으로 저장했어요.`)}><Avatar name={person.name} url={person.reference_url} size={22}/>{person.name}</button>)}</div>}
        <form onSubmit={event => { event.preventDefault(); const name = (names[index] || '').trim(); if (name) onLabel(index, { name }, `${name}님을 새 인물로 저장했어요.`); }}>
          <input aria-label={`${index + 1}번째 사람 새 이름`} placeholder="새 이름" maxLength={80} value={names[index] || ''} onChange={event => setNames(old => ({ ...old, [index]: event.target.value }))} disabled={busy}/>
          <button className="editor-button small" type="submit" disabled={busy || !(names[index] || '').trim()}><UserPlus size={14}/>저장</button>
        </form>
        <button className="editor-text-button who-ignore" disabled={busy} onClick={() => onLabel(index, { ignore: true }, '사람이 아닌 것으로 표시했어요.')}><UserX size={13}/>사람 아님</button>
      </div>
    </article>)}
  </section>;
}
