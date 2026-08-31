export const byId = id => document.getElementById(id);
export function esc(value) { return String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]); }
export function formatBytes(value) { const bytes=Number(value); if(!Number.isFinite(bytes))return '—'; if(bytes<1024)return `${bytes} B`; if(bytes<1024**2)return `${(bytes/1024).toFixed(1)} KB`; return `${(bytes/1024**2).toFixed(1)} MB`; }
export function statusLabel(status) { return ({created:'新增',modified:'修改',deleted:'删除'})[status] || status; }
export function showToast(message) { const node=byId('toast'); if(!node)return; node.textContent=message; node.classList.add('show'); clearTimeout(showToast.timer); showToast.timer=setTimeout(()=>node.classList.remove('show'),1700); }
export function setQueryState(values) { const params=new URLSearchParams(location.search); Object.entries(values).forEach(([key,value])=>{if(value===null||value===undefined||value==='')params.delete(key);else params.set(key,String(value));}); history.replaceState(null,'',`${location.pathname}?${params.toString()}`); }
