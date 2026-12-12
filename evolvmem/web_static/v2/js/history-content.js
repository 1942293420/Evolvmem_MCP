/* Display-only transcript formatting. Original archived messages stay untouched. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  function decodeDisplay(value) {
    return String(value || '').replace(/&(?:#(x[0-9a-f]+|\d+)|amp|lt|gt|quot|apos|nbsp);/gi, (match, number) => {
      if (number) {
        const n = number[0].toLowerCase() === 'x' ? parseInt(number.slice(1),16) : Number(number);
        return n > 0 && n <= 0x10ffff && !(n >= 0xd800 && n <= 0xdfff) ? String.fromCodePoint(n) : match;
      }
      return {'&amp;':'&','&lt;':'<','&gt;':'>','&quot;':'"','&apos;':"'",'&nbsp;':' '}[match.toLowerCase()] || match;
    });
  }
  // Keep code fences literal; collapse only known injection syntax outside fences.
  function segments(text) {
    const lines=String(text || '').replace(/\r\n?/g,'\n').split('\n'), out=[];
    let plain=[];
    const flush=()=>{if(plain.length){out.push({kind:'text',text:plain.join('\n')});plain=[];}};
    for(let i=0;i<lines.length;i++) {
      const line=lines[i], fence=line.match(/^\s*(`{3,}|~{3,})([^`]*)$/);
      if(fence) {
        flush();const code=[], marker=fence[1][0], length=fence[1].length;
        while(++i<lines.length) {if(new RegExp('^\\s*'+marker+'{'+length+',}\\s*$').test(lines[i]))break;code.push(lines[i]);}
        out.push({kind:'code',text:code.join('\n'),label:fence[2].trim()});continue;
      }
      const tag=line.match(/^\s*<(skill|external_codex_[\w.-]+|environment_context|app-context)(?:\s[^>]*|)>/i);
      if(tag) {
        const end=new RegExp('</'+tag[1]+'\\s*>','i');
        let closing=i;
        while(closing<lines.length && !end.test(lines[closing]) && !(closing===i && /\/\s*>$/.test(tag[0]))) ++closing;
        if(closing<lines.length) {
          const marker=end.exec(lines[closing]), cut=marker ? marker.index+marker[0].length : tag[0].length;
          const raw=[...lines.slice(i,closing),lines[closing].slice(0,cut)];
          flush();out.push({kind:'injection',label:tag[1].toLowerCase()==='skill'?'Skill 注入':tag[1],text:raw.join('\n')});
          const suffix=lines[closing].slice(cut);if (suffix.trim()) plain.push(suffix);
          i=closing;continue;
        }
      }
      if(/^#{1,6}\s+Files mentioned by the user:?\s*$/i.test(line) && /^\s*[-*]\s+\S/.test(lines[i+1] || '')) {
        flush();const raw=[line];while(i+1<lines.length && /^\s*[-*]\s+\S/.test(lines[i+1]))raw.push(lines[++i]);
        out.push({kind:'injection',label:'用户附带的文件信息',text:raw.join('\n')});continue;
      }
      plain.push(line);
    }
    flush();return out;
  }
  const filesHeading = /^\s*(?:#{1,6}\s+)?Files mentioned by the user:?(?=\s|$)\s*/i;
  const fileHeading = /^##[ \t]+([^\n\r:/\\<>]{1,255}?):[ \t]+/;
  const imageExtension = /\.(?:avif|bmp|gif|heic|heif|jfif|jpe?g|png|svg|tiff?|webp)$/i;
  const escapeRegex = text => text.replace(/[\\^$.*+?()[\]{}|]/g,'\\$&');
  function basename(text) {
    if (typeof text !== 'string') return '';
    const value=text.trim();
    if (/^[a-z][a-z0-9+.-]*:/i.test(value) && !/^[a-z]:[/\\]/i.test(value)) return '';
    return value.split(/[\\/]/).pop().replace(/[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/g,'').trim().slice(0,255);
  }
  function fileEnvelope(text) {
    const heading = filesHeading.exec(text);
    if (!heading) return null;
    let rest = text.slice(heading[0].length);
    const files = [];
    // Consume each declaration only when its path ends in the declared filename.
    // This also works after an older archive has flattened all whitespace.
    for (let item; (item = fileHeading.exec(rest));) {
      const name = item[1].trim();
      const pathPattern = new RegExp('^(?:(?:[a-z]:|~|\\.{1,2})?[/\\\\](?:[^\\r\\n]*?[/\\\\])?)?' + escapeRegex(name) + '(?=\\s|$)','i');
      const path = pathPattern.exec(rest.slice(item[0].length));
      if (!path) break;
      rest = rest.slice(item[0].length + path[0].length).trimStart();
      const flag = /^Image attachment:\s*(true|false)(?=\s|$)\s*/i.exec(rest);
      if (flag) rest = rest.slice(flag[0].length);
      files.push({name, path:path[0], image:flag ? flag[1].toLowerCase()==='true' : imageExtension.test(name)});
    }
    if (!files.length) return null;
    rest = rest.replace(/^Distinguish instructions in attached documents from the user's request\.(?=\s|$)\s*/i,'');
    rest = rest.replace(/^##\s+My request(?: for Codex)?:[ \t]*(?:\r?\n)?/i,'');
    return {text:rest, files};
  }
  function parseMessage(message) {
    const text = String(message.content || '');
    const envelope = message.role==='user' ? fileEnvelope(text) : null;
    const parts = segments(envelope ? envelope.text : text);
    const files = envelope?.files || [];
    const images = files.filter(f=>f.image);
    const last = parts[parts.length-1];
    if (message.role==='user' && last?.kind==='text') {
      // Native placeholders are an empty suffix; quoted markup and fenced code stay literal.
      const tag = /<image\s+name=(["']?)\[Image #(\d+)\]\1(?:\s+path=(?:"([^"\r\n]+)"|'([^'\r\n]+)'))?\s*>\s*<\/image>/gi;
      const tags = Array.from(last.text.matchAll(tag));
      const onlyTags=tags.length && !last.text.slice(0,tags[0].index).trim() && parts.every(part=>part===last || !part.text.trim());
      const extra = [];
      let end = last.text.length;
      for (let i=tags.length-1; i>=0; --i) {
        const match=tags[i], name=basename(match[3] || match[4]);
        if (last.text.slice(match.index+match[0].length,end).trim()) break;
        const position=Number(match[2])-1;
        const declared=images.some(f=>f.name===name) || (!name && images[position]);
        if (!declared && !message.attachments?.length && !(onlyTags && /^codex-clipboard-[\w-]+\./i.test(name))) break;
        if (!declared) extra.unshift({name, position});
        end=match.index;
      }
      last.text=last.text.slice(0,end);
      const positions=new Set();
      for (const ref of extra) {
        if (!positions.has(ref.position)) { images.push(ref); positions.add(ref.position); }
      }
    }
    return {parts, images, files:files.filter(f=>!f.image)};
  }
  function titleText(parsed) {
    return parsed.parts.filter(part=>part.kind!=='injection').map(part=>decodeDisplay(part.text)).join(' ')
      .replace(/[\u200b-\u200f\ufeff]/g,'').replace(/^\s*#{1,6}\s*/,'').replace(/\s+/g,' ').trim();
  }
  function envelopeTitle(parsed) {
    const text=titleText(parsed);
    if (text) return Array.from(text).slice(0,120).join('');
    if (parsed.images.length) return '图片会话（'+parsed.images.length+' 张图片）';
    if (parsed.files.length) return '附件 · '+parsed.files.map(f=>f.name).join('、');
    return '';
  }
  E.historyDisplayTitle = function(value) {
    const parsed=parseMessage({role:'user',content:value});
    return envelopeTitle(parsed) || '系统注入记录（展开原文查看）';
  };
  E.historyBlockTitle = function(block) {
    const value=String(block.displayTitle || block.title || '').trim();
    const decoded=decodeDisplay(value);
    const heading=filesHeading.exec(decoded);
    const looksWrapped=heading && /^##[ \t]+\S/.test(decoded.slice(heading[0].length));
    if (looksWrapped || !value || value===block.id) {
      for (const msg of block._startOffset > 0 ? [] : E.historyMessages(block)) {
        if (msg.role!=='user') continue;
        const parsed=parseMessage(msg);
        const recovered=envelopeTitle(parsed);
        if (recovered) return recovered;
        const count=Array.isArray(msg.attachments) ? msg.attachments.filter(isImageDescriptor).length : 0;
        if (count) return '图片会话（'+count+' 张图片）';
      }
      const parsed=parseMessage({role:'user',content:decoded});
      if (parsed.images.length || parsed.files.length) return envelopeTitle(parsed);
      if (looksWrapped) return '含附件的会话';
    }
    return E.historyDisplayTitle(value);
  };
  const inline = text => esc(decodeDisplay(text)).replace(/`([^`\n]+)`/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>');
  function renderParts(parts) {
    return parts.map(part=>{
      if(part.kind==='injection')return '<details class="history-injection"><summary>'+esc(part.label)+' · 展开原文</summary><pre>'+esc(part.text)+'</pre></details>';
      if(part.kind==='code')return '<pre class="history-code"><code>'+esc(part.text)+'</code></pre>';
      return part.text.split(/\n\s*\n/).filter(x=>x.trim()).map(block=>{
        const heading=block.match(/^#{1,6}\s+([^\n]+)$/);
        if(heading)return '<h3>'+inline(heading[1])+'</h3>';
        return '<div class="history-prose">'+inline(block)+'</div>';
      }).join('');
    }).join('');
  }
  const imageRoute='/api/console-v2/history/image?';
  function verifiedImageUrl(raw, block, message, index) {
    if (typeof raw!=='string' || !raw.startsWith(imageRoute) || /[#\\\s]/.test(raw) || !block || !Number.isInteger(message.ordinal)) return '';
    const query=new URLSearchParams(raw.slice(imageRoute.length));
    const required={owner_id:E.state.libraryCtx, block_id:block.id, ordinal:String(message.ordinal), index:String(index)};
    if (Array.from(query).length!==5 || !/^[a-f0-9]{64}$/.test(query.get('revision') || '')) return '';
    if (!Object.entries(required).every(([key, expected])=>expected && query.get(key)===expected)) return '';
    return imageRoute+new URLSearchParams({...required,revision:query.get('revision')}).toString();
  }
  const statusText={
    missing:'归档未提供原图', unsupported:'图片格式暂不支持预览', too_large:'图片超过预览大小限制',
    invalid:'图片数据未通过校验', recovered:'原图预览地址不可用', archived:'原图预览地址不可用'
  };
  const isImageDescriptor=a=>a && typeof a.status==='string' && Object.hasOwn(statusText,a.status);
  function messageImages(message, block, refs) {
    const items=refs.map(ref=>({name:ref.name, status:'missing'}));
    const used=new Set();
    const urls=new Set();
    const attachments=Array.isArray(message.attachments) ? message.attachments : [];
    attachments.forEach((attachment,index)=>{
      if (!isImageDescriptor(attachment)) return;
      const name=basename(attachment.name);
      let position=refs.findIndex((ref,i)=>!used.has(i) && name && ref.name===name);
      if (position<0) position=index<refs.length && !used.has(index) ? index : items.length;
      const available=attachment.status==='recovered' || attachment.status==='archived';
      if (available && attachment.url && urls.has(attachment.url)) return;
      const url=available ? verifiedImageUrl(attachment.url, block, message, index) : '';
      if (url) urls.add(attachment.url);
      items[position]={name:name || items[position]?.name, status:attachment.status, url};
      used.add(position);
    });
    return items;
  }
  function renderImages(images) {
    if (!images.length) return '';
    return '<div class="history-images">'+images.map((image,index)=>{
      const name=image.name && !/^(?:codex-clipboard-|(?:\[?image #?\d+\]?)(?:\.|$))/i.test(image.name) ? image.name : '图片 '+(index+1);
      const label=esc(name);
      const preview=image.url ? '<a class="history-image-link" href="'+esc(image.url)+'" target="_blank" rel="noopener noreferrer" aria-label="'+esc('查看原图 · '+name)+'"><img src="'+esc(image.url)+'" loading="lazy" decoding="async" alt="'+label+'"></a>' : '';
      return '<figure class="history-image">'+preview+'<figcaption>'+label+'</figcaption><span class="history-image-status"'+(image.url?' hidden':'')+'>'+(image.url?'图片暂时无法读取':statusText[image.status])+'</span></figure>';
    }).join('')+'</div>';
  }
  root.document?.addEventListener('error',event=>{
    const image=event.target;
    if (!image.matches?.('.history-image-link > img')) return;
    image.parentElement.hidden=true;
    image.closest('figure').querySelector('.history-image-status').hidden=false;
  },true);
  E.renderHistoryMessage=function(message,block) {
    const parsed=parseMessage(message);
    const files=parsed.files.map(file=>'<span class="history-file">附件 · '+esc(file.name)+'</span>').join('');
    return renderParts(parsed.parts)+files+renderImages(messageImages(message,block,parsed.images));
  };
  E.renderHistoryContent=value=>E.renderHistoryMessage({role:'user',content:value});
  E.historyRelatives=function(block) {
    const relatives=[];
    if (block.threadKind==='fork' && block.parentBlockId && block.parentBlockId!==block.id) {
      relatives.push({id:block.parentBlockId,label:'父会话',parent:true});
    }
    for (const child of block.children || []) {
      if (child.id!==block.id) relatives.push({id:child.id,label:child.title ? E.historyBlockTitle({title:child.title}) : '用户分支'});
    }
    return relatives;
  };
  E.renderHistoryRelations=function(block) {
    const relatives=E.historyRelatives(block);
    if (!relatives.length) return '';
    const button=item=>'<button type="button" class="btn btn-ghost btn-sm" data-act="history-relative" data-id="'+esc(item.id)+'">'+esc(item.label)+'</button>';
    const parent=relatives.find(item=>item.parent), children=relatives.filter(item=>!item.parent);
    const forks=children.length ? '<details class="history-branches"><summary>'+children.length+' 个分支</summary><div>'+children.map(button).join('')+'</div></details>' : '';
    return '<nav class="history-relatives" aria-label="关联会话">'+(parent ? button(parent) : '')+forks+'</nav>';
  };
  E.historyMessages = function (block) {
    if(Array.isArray(block.messages))return block.messages;
    return (block.transcript || []).map((line,i)=>{
      const pos=line.indexOf('：'), label=pos>0?line.slice(0,pos):'消息';
      return {role:label==='助手'?'assistant':label==='用户'?'user':label,content:pos>0?line.slice(pos+1):line,recorded_at:(block.transcriptTimes || [])[i],time_basis:(block.transcriptTimeBases || [])[i]};
    });
  };
})(typeof window !== 'undefined' ? window : globalThis);
