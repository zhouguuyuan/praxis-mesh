import type { Task } from './data';

export function TaskDefinition({task,onReuse,disabled}:{task:Task;onReuse:()=>void;disabled:boolean}) {
  return <section className="task-definition" aria-label="任务定义">
    <div className="section-toolbar"><h3>任务定义</h3><button className="secondary-button" disabled={disabled} onClick={onReuse}>用作新任务草稿</button></div>
    <details><summary>查看背景、约束和验收条件</summary>
      <h4>背景资料</h4><pre>{task.context||'未提供背景资料'}</pre>
      <h4>执行约束</h4>{task.constraints?.length?<ul>{task.constraints.map((item,index)=><li key={index}>{item}</li>)}</ul>:<p className="hint">未提供额外约束；原生权限与审批仍有效。</p>}
      <h4>验收条件</h4>{task.acceptance?.length?<ol>{task.acceptance.map((item,index)=><li key={index}>{item}</li>)}</ol>:<p className="hint">未提供验收条件，不能据此宣告目标完成。</p>}
      <p className="hint">这里是已保存的任务定义，不代表已经执行、验证或获得额外权限。</p>
    </details>
  </section>;
}
