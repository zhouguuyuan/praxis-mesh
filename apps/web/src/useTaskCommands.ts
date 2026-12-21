import { useMutation, useMutationState, useQueryClient } from '@tanstack/react-query';
import { request } from './api';
import type { Run, Task } from './data';

type Definition = Pick<Task, 'workspace_id' | 'goal'> & {context:string; constraints:string[]; acceptance:string[]};
type Target = {taskId:string; workspaceId:string};
type Launch = Target & {
  runtime:string; terminal:boolean; execution_mode?:'managed'|'native'; channel?:string;
  model?:string; timeout?:number; session_id?:string; resume_from_run_id?:string;
};
type RunTarget = Target & {runId:string};

// 在用户动作处生成键，而不是在请求发送时生成；同一 mutation 始终带同一个键。
function useCommand<T extends object, R>(name:string, scope:string,
    prepare:(target:T)=>[string, object?], applied:(result:R,target:T)=>void|Promise<void>) {
  const mutationKey = [name,scope];
  const mutation = useMutation({mutationKey,retry:false,
    mutationFn:({target,key}:{target:T;key:string})=>{
      const [path,body] = prepare(target);
      return request<R>(path,{method:'POST',headers:{'Idempotency-Key':key},body:JSON.stringify(body)});
    },
    onSuccess:(result,{target})=>applied(result,target),
  });
  const states = useMutationState({filters:{mutationKey,exact:true}});
  const last = states.at(-1);
  return {
    mutate:(target:T)=>mutation.mutate({target,key:crypto.randomUUID()}),
    reset:mutation.reset, error:mutation.error, isPending:mutation.isPending,
    pending:states.some(state=>state.status==='pending'),
    last, target:(last?.variables as {target:T}|undefined)?.target,
  };
}

export function useTaskCommands(taskId:string, onCreated:(task:Task)=>void, onCompleted:(id:string)=>void) {
  const cache = useQueryClient();
  function refreshWorkspace(workspaceId:string) {
    return cache.invalidateQueries({queryKey:['tasks',workspaceId]});
  }
  async function refreshRun(_:unknown,target:Target) {
    await Promise.all([cache.invalidateQueries({queryKey:['runs',target.taskId]}),
      cache.invalidateQueries({queryKey:['recent-runs',target.workspaceId]}),refreshWorkspace(target.workspaceId)]);
  }
  const addTask = useCommand<Definition,Task>('task-create','',input=>['/tasks',input],task=>{
    cache.setQueryData<Task[]>(['tasks',task.workspace_id],current=>[...(current??[]).filter(item=>item.id!==task.id),task]);
    onCreated(task);
    void refreshWorkspace(task.workspace_id);
  });
  const launch = useCommand<Launch,Run>('task-launch',taskId,
    ({taskId,workspaceId:_,...options})=>[`/tasks/${taskId}/runs`,options],refreshRun);
  const complete = useCommand<Target & {evidence:Record<string,string>},Task>('task-complete',taskId,
    target=>[`/tasks/${target.taskId}/complete`,{evidence:target.evidence}],(_,target)=>{
      onCompleted(target.taskId);
      return refreshWorkspace(target.workspaceId);
    });
  const cancel = useCommand<RunTarget,unknown>('run-cancel',taskId,target=>[`/runs/${target.runId}/cancel`],refreshRun);
  const recover = useCommand<RunTarget,Run>('run-recover',taskId,
    target=>[`/tasks/${target.taskId}/runs/${target.runId}/recover`,{owner_stopped:true}],refreshRun);
  return {addTask,launch,complete,cancel,recover};
}
