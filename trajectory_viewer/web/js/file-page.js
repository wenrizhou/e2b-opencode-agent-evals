import {renderFileViewer} from './file-viewer.js';
import {renderSideBySideDiff} from './diff-viewer.js';
import {appURL} from './api.js';
import {byId} from './ui.js';

const params = new URLSearchParams(location.search);
const type = params.get('type') || 'preview';
const path = params.get('path') || '';
const turn = Number(params.get('turn')) || 0;
byId('file-page-title').textContent = path || '完整文件查看';
byId('file-page-meta').textContent = type === 'task-preview'
  ? '任务输入文件'
  : `第 ${turn} 轮 · ${type === 'diff' ? '左右对照' : params.get('version') || 'after'}`;
byId('back-button').addEventListener('click', () => { if (history.length > 1) history.back(); else location.href = appURL('/'); });

if (!path || (type !== 'task-preview' && !turn)) {
  byId('file-page-root').innerHTML = '<div class="page-status error">缺少文件路径或轮次参数</div>';
} else if (type === 'task-preview') {
  renderFileViewer(byId('file-page-root'), {
    full: true, taskEntryId: params.get('id'), path,
  });
} else if (type === 'diff') {
  if ((params.get('mode') || 'intra') !== 'intra') {
    byId('file-page-root').innerHTML = '<div class="page-status error">仅支持单个模型修改前后的文件对照</div>';
  } else {
    renderSideBySideDiff(byId('file-page-root'), {
      full: true, mode: 'intra', run: params.get('run'), turn, path,
    });
  }
} else {
  renderFileViewer(byId('file-page-root'), {full: true, run: params.get('run'), turn, path, version: params.get('version') || 'after'});
}
