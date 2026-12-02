import { useState } from 'react';
import { Check, ScanFace, UserPlus, UserX } from 'lucide-react';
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
  const [fixing, setFixing] = useState<Record<number, boolean>>({});
  const [search, setSearch] = useState<Record<number, string>>({});
  const faces = (photo.faces || []).map((face, index) => ({ face, index }));
  const unknown = faces.filter(({ face }) => !face.person_id && !face.ignored);
  const auto = faces.filter(({ face }) => face.person_id && face.source === 'auto');
  if (!unknown.length && !auto.length) return null;
  const taken = new Set(faces.map(({ face }) => face.person_id).filter(Boolean));
  const personOf = (id?: string | null) => album.people.find(person => person.id === id);

  function choices(index: number, current?: string | null) {
    // Every person in the album can be picked; someone already on another face here is moved.
    const query = (search[index] || '').trim().toLowerCase();
    const others = album.people.filter(person => person.id !== current && (!query || person.name.toLowerCase().includes(query)));
    return <>
      {album.people.length > 0 && <div className="who-pick">
        <span>기존 인물에서 고르기</span>
        {album.people.length > 6 && <input aria-label={`${index + 1}번째 사람 인물 검색`} placeholder="이름 검색" value={search[index] || ''} onChange={event => setSearch(old => ({ ...old, [index]: event.target.value }))} disabled={busy}/>}
        {others.length > 0 ? <div className="who-chips">{others.map(person => { const elsewhere = taken.has(person.id); return <button key={person.id} disabled={busy} title={elsewhere ? '이 사진의 다른 얼굴에 지정된 인물이에요. 고르면 이 얼굴로 옮겨요.' : undefined} onClick={() => onLabel(index, { person_id: person.id }, elsewhere ? `${person.name}님을 이 얼굴로 옮겼어요.` : `${person.name}님으로 저장했어요.`)}><Avatar name={person.name} url={person.reference_url} size={22}/>{person.name}{elsewhere && <small>다른 얼굴</small>}</button>; })}</div>
          : <small className="who-empty">{query ? '찾는 이름이 없어요.' : '고를 수 있는 다른 인물이 없어요.'}</small>}
      </div>}
      <form onSubmit={event => { event.preventDefault(); const name = (names[index] || '').trim(); if (name) onLabel(index, { name }, `${name}님을 새 인물로 저장했어요.`); }}>
        <input aria-label={`${index + 1}번째 사람 새 이름`} placeholder="새 이름" maxLength={80} value={names[index] || ''} onChange={event => setNames(old => ({ ...old, [index]: event.target.value }))} disabled={busy}/>
        <button className="editor-button small" type="submit" disabled={busy || !(names[index] || '').trim()}><UserPlus size={14}/>저장</button>
      </form>
      <button className="editor-text-button who-ignore" disabled={busy} onClick={() => onLabel(index, { ignore: true }, '사람이 아닌 것으로 표시했어요.')}><UserX size={13}/>사람 아님</button>
    </>;
  }

  return <section className="who-is-this" aria-label="이 사람은 누구예요?">
    {auto.length > 0 && <>
      <h3><ScanFace size={16}/> 자동으로 찾은 사람 <span>{auto.length}명</span></h3>
      <p className="editor-help">앨범에서 이미 이름을 붙인 얼굴과 닮아서 자동으로 이름을 붙였어요. 틀렸다면 고쳐 주세요.</p>
      {auto.map(({ face, index }) => { const person = personOf(face.person_id); return <article className="who-card auto" key={`auto-${index}`}>
        <div className="who-face" role="img" aria-label={person?.name || face.description || `${index + 1}번째 사람`} style={faceStyle(photo.display_url, face.box)}/>
        <div className="who-body">
          <strong className="who-guess">{person?.name || '알 수 없는 인물'}{face.similarity != null && <small>닮은 정도 {Math.round(face.similarity * 100)}%</small>}</strong>
          {!fixing[index] ? <div className="who-actions">
            <button className="editor-button small" disabled={busy || !person} onClick={() => person && onLabel(index, { person_id: person.id }, `${person.name}님이 맞다고 저장했어요.`)}><Check size={14}/>맞아요</button>
            <button className="editor-text-button" disabled={busy} onClick={() => setFixing(old => ({ ...old, [index]: true }))}>다른 사람이에요</button>
          </div> : choices(index, face.person_id)}
        </div>
      </article>; })}
    </>}
    {unknown.length > 0 && <>
      <h3>이 사람은 누구예요? <span>{unknown.length}명</span></h3>
      <p className="editor-help">Claude가 사진에서 찾은 사람이에요. 한 번 이름을 붙이면 앨범의 다른 사진에서도 같은 얼굴을 찾아 자동으로 이름을 붙여요.</p>
      {unknown.map(({ face, index }) => { const guess = personOf(face.suggested_person_id); return <article className="who-card" key={index}>
        <div className="who-face" role="img" aria-label={face.description || `${index + 1}번째 사람`} style={faceStyle(photo.display_url, face.box)}/>
        <div className="who-body">
          <small>{face.detector === 'opencv' ? <><span className="who-new">새로 찾은 얼굴</span> Claude가 놓친 얼굴을 서버가 찾았어요</> : face.description || `${index + 1}번째 사람`}</small>
          {guess && !taken.has(guess.id) && <div className="who-suggest">
            <span><Avatar name={guess.name} url={guess.reference_url} size={22}/>{guess.name}님일까요?</span>
            <button className="editor-button small" disabled={busy} onClick={() => onLabel(index, { person_id: guess.id }, `${guess.name}님으로 저장했어요.`)}><Check size={14}/>맞아요</button>
          </div>}
          {choices(index)}
        </div>
      </article>; })}
    </>}
  </section>;
}
