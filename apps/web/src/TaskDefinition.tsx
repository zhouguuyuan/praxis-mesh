import type { Task } from './data';

export function TaskDefinition({task,onReuse,disabled}:{task:Task;onReuse:()=>void;disabled:boolean}) {
  return <section className="task-definition" aria-label="Task definition">
    <div className="section-toolbar"><h3>Task definition</h3><button className="secondary-button" disabled={disabled} onClick={onReuse}>Use as new task draft</button></div>
    <details><summary>View background, constraints and acceptance criteria</summary>
      <h4>Background</h4><pre>{task.context||'No background provided'}</pre>
      <h4>Constraints</h4>{task.constraints?.length?<ul>{task.constraints.map((item,index)=><li key={index}>{item}</li>)}</ul>:<p className="hint">No additional constraints; native permissions and approvals still apply.</p>}
      <h4>Acceptance criteria</h4>{task.acceptance?.length?<ol>{task.acceptance.map((item,index)=><li key={index}>{item}</li>)}</ol>:<p className="hint">No acceptance criteria provided; goal completion cannot be declared.</p>}
      <p className="hint">This is the saved task definition; it does not mean anything was executed, verified or granted extra permissions.</p>
    </details>
  </section>;
}
