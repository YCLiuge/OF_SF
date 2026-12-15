// Prepare a complete manifest locally. Only changed object bytes cross the admin API.
export function sizeText(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KiB';
  return (bytes / 1048576).toFixed(2) + ' MiB';
}

export function changes(active, draft) {
  const previous = new Map(active.map(f => [f.path, f]));
  const diff = new Map();
  for (const item of draft) {
    const old = previous.get(item.path);
    if (!old) diff.set(item.path,'新增');
    else if (['type','sha256','module_id','priority'].some(key => item[key] !== old[key])) diff.set(item.path,'替换');
    previous.delete(item.path);
  }
  for (const path of previous.keys()) diff.set(path,'移除');
  return diff;
}

async function digest(bytes) {
  const buffer = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(buffer),x=>x.toString(16).padStart(2,'0')).join('');
}

async function classify(name, existing) {
  if (existing) return existing;
  if (name === 'mod.dll') return {path:'Mods/mod.dll',type:'host'};
  if (name === 'Chat.Client.dll') return {path:'UserLibs/Chat.Client.dll',type:'data'};
  const image = /^(.+)\.(png|jpe?g)$/i.exec(name);
  if (image) {
    // The signed PC/Android path must be ASCII. Re-selecting a localized
    // filename replaces that same entry, even after its image has changed.
    const stem = /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$/.test(image[1]) ? image[1] :
      'img-' + (await digest(new TextEncoder().encode(image[1].normalize('NFC')))).slice(0,24);
    return {path:'Resources/emoji/'+stem+'.'+image[2].toLowerCase(),type:'media'};
  }
  throw Error('新增模块请用包含 spec.json 的目录导入，保留模块编号和加载顺序。');
}

function inputs(selected, draft) {
  if (selected[0].webkitRelativePath) return fromFolder(selected);
  return Promise.all(selected.map(async file => {
    const matches = draft.filter(f => f.path.split('/').at(-1) === file.name);
    if (matches.length > 1) throw Error('存在同名文件，请导入发布目录。');
    return [await classify(file.name, matches[0]), file];
  }));
}

async function fromFolder(selected) {
  const names = new Map(selected.map(f => [f.webkitRelativePath.split('/').slice(1).join('/'), f]));
  const spec = names.get('spec.json');
  if (!spec || spec.size > 262144) throw Error('请选择含 spec.json 和 source 子目录的发布目录。');
  const parsed = JSON.parse(await spec.text());
  if (parsed.schema !== 1 || !Array.isArray(parsed.files) || !parsed.files.length) throw Error('请检查发布目录的文件表。');
  return parsed.files.map(({source,path,type,module_id,priority,sha256}) => {
    const file = names.get('source/' + source);
    if (!file || typeof path !== 'string' || !/^[a-f0-9]{64}$/.test(sha256))
      throw Error('清单缺少源文件或摘要，请检查 ' + String(source));
    return [{path,type,module_id,priority},file,sha256];
  });
}

export async function collectFiles(draft, selected, limits, signal) {
  if (!globalThis.crypto?.subtle) throw Error('请用 HTTPS 或本机地址打开管理台，以校验文件摘要。');
  const merged = new Map(draft.map(f => [f.path.toLowerCase(), f]));
  const seen = new Set();
  const entries = await inputs(selected, draft);
  for (const [meta, local, expected] of entries) {
    signal.throwIfAborted();
    const key = meta.path.toLowerCase();
    if (seen.has(key)) throw Error('选择的文件路径重复，请检查 ' + meta.path);
    seen.add(key);
    if (!local.size || local.size > limits.file_bytes) throw Error(local.name + ' 为空或超过单文件限制。');
    const sha256 = await digest(await local.arrayBuffer());
    if (!expected && !merged.has(key) && meta.type === 'media' &&
        [...merged.values()].some(f => f.sha256 === sha256 && f.path.startsWith('Resources/emoji/'))) continue;
    if (expected && sha256 !== expected) throw Error('文件与清单的摘要不符，请检查 ' + meta.path);
    merged.set(key,{...meta,sha256,size:local.size,local});
  }
  const files = [...merged.values()];
  if (files.length > limits.files || files.reduce((n,f)=>n+f.size,0)>limits.total_bytes)
    throw Error('发布清单超限，最多 ' + limits.files + ' 个文件，总计 ' + sizeText(limits.total_bytes) + '。');
  return files;
}

export async function sendObjects(request, current, draft, signal, progress) {
  const known = new Set(current.files.map(f=>f.sha256));
  const objects = new Map(draft.filter(f => f.local && !known.has(f.sha256)).map(f => [f.sha256, f.local]));
  const total = [...objects.values()].reduce((n,f)=>n+f.size,0);
  let sent = 0;
  for (const [sha256,file] of objects) {
    const size = file.size;
    let offset = 0;
    while (offset < size) {
      signal.throwIfAborted();
      const bytes = new Uint8Array(await file.slice(offset, offset + current.limits.chunk_bytes).arrayBuffer());
      const data = btoa(String.fromCharCode(...bytes));
      signal.throwIfAborted();
      const ack = await request({action:'chunk',sha256,size,offset,data});
      if (ack.sha256 !== sha256 || !Number.isSafeInteger(ack.offset) || ack.offset <= offset || ack.offset > size)
        throw Error('上传进度未确认，请重试。');
      sent += ack.offset - offset;
      offset = ack.offset;
      progress(sent,total);
    }
  }
}
