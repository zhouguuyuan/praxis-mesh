import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, MarkerType, Position, ReactFlow } from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
import { runtimeLabel } from './data';
import './OrganizationGraph.css';

type GraphAgent = {id:string;runtime:string;lifecycle:string;work_status:string};
type GraphRole = {id:string;name:string;status:string;capacity:number};
type GraphAppointment = {id:string;agent_id:string;role_id:string;status:string;expires_at:number;token:number};
type GraphMessage = {id:string;sender:string;role_id:string|null;kind:string;mode:string;content:string;created_at:number};

export function OrganizationGraph({agents,roles,appointments,messages,now}:{
  agents:GraphAgent[];roles:GraphRole[];appointments:GraphAppointment[];messages:GraphMessage[];now:number;
}) {
  const canvas=useRef<HTMLDivElement>(null);
  const [size,setSize]=useState('');
  const [selected,setSelected]=useState('');
  useEffect(()=>{
    if(!canvas.current)return;
    const observer=new ResizeObserver(([entry])=>{
      const {width,height}=entry.contentRect;
      if(width>0&&height>0)setSize(`${Math.round(width)}x${Math.round(height)}`);
    });
    observer.observe(canvas.current);
    return()=>observer.disconnect();
  },[]);
  const graph=useMemo(()=>{
    const nodes:Node[]=[];
    const edges:Edge[]=[];
    const descriptions=new Map<string,string>();
    const agentIds=new Set(agents.map(agent=>agent.id));
    const roleIds=new Set(roles.map(role=>role.id));
    const aliveAgents=new Set(agents.filter(agent=>agent.lifecycle==='alive').map(agent=>agent.id));
    const activeRoles=new Set(roles.filter(role=>role.status==='active').map(role=>role.id));
    const current=appointments.filter(item=>item.expires_at>now&&(item.status==='switching'||
      (item.status==='active'&&aliveAgents.has(item.agent_id)&&activeRoles.has(item.role_id))));
    function node(id:string,kind:string,name:string,summary:string,recordId:string,index:number,description:string) {
      descriptions.set(id,description);
      nodes.push({id,position:{x:kind==='role'?420:0,y:index*154+(kind==='role'?77:0)},
        className:`org-flow-node org-flow-${kind}`,sourcePosition:Position.Right,targetPosition:Position.Left,
        ariaLabel:description,style:{width:240},data:{label:<div className="org-graph-label" data-node-kind={kind} data-record-id={recordId} title={description}>
          <span>{kind==='agent'?'登记 Agent':kind==='role'?'职责':'消息来源记录'}</span>
          <strong>{name}</strong><span>{summary}</span><small>{recordId}</small>
        </div>}});
    }
    agents.forEach((agent,index)=>node(`agent:${agent.id}`,'agent',runtimeLabel(agent.runtime),
      `${agent.lifecycle} / ${agent.work_status}`,agent.id,index,
      `登记 Agent ${agent.id}；Runtime ${runtimeLabel(agent.runtime)}；生命周期 ${agent.lifecycle}；工作状态 ${agent.work_status}。登记不证明当前在线。`));
    roles.forEach((role,index)=>{
      const active=current.filter(item=>item.role_id===role.id&&item.status==='active').length;
      const reserved=current.filter(item=>item.role_id===role.id&&item.status==='switching').length;
      const vacancy=role.status==='active'?Math.max(0,role.capacity-active-reserved):0;
      const summary=`有效任职 ${active}/${role.capacity}${reserved?`；切换预留 ${reserved}（非授权）`:''}${vacancy?`；空缺 ${vacancy}`:''}${role.status!=='active'?`；${role.status}`:''}`;
      node(`role:${role.id}`,'role',role.name,summary,role.id,index,`职责 ${role.name}；${summary}；${role.id}`);
    });
    function edge(id:string,source:string,target:string,kind:string,label:string,description:string) {
      descriptions.set(id,description);
      edges.push({id,source,target,type:kind==='message'?'default':'smoothstep',className:`org-graph-edge-${kind}`,
        label,ariaLabel:description,markerEnd:{type:MarkerType.ArrowClosed,color:'var(--graph-accent)'},
        style:{stroke:'var(--graph-accent)',strokeWidth:2,strokeDasharray:kind==='message'?'7 4':kind==='reserved'?'2 4':undefined},
        labelStyle:{fill:'var(--text)',fontSize:11},labelBgStyle:{fill:'var(--surface)'},labelBgPadding:[5,3]});
    }
    current.forEach(item=>{
      if(!agentIds.has(item.agent_id)||!roleIds.has(item.role_id))return;
      const reserved=item.status==='switching';
      edge(`appointment:${item.id}`,`agent:${item.agent_id}`,`role:${item.role_id}`,reserved?'reserved':'appointment',reserved?'切换预留（非授权）':'有效任职',
        `${reserved?'切换预留，等待清理，不是执行授权':'有效任职'}；Agent ${item.agent_id} → 职责 ${item.role_id}；代次 ${item.token}；到期 ${new Date(item.expires_at*1000).toLocaleString()}；${item.id}`);
    });
    const sources=new Map<string,number>();
    const grouped=new Map<string,GraphMessage[]>();
    messages.forEach(message=>{
      if(!message.role_id||!roleIds.has(message.role_id))return;
      const key=JSON.stringify([message.sender,message.role_id]);
      grouped.set(key,[...(grouped.get(key)??[]),message]);
      if(!agentIds.has(message.sender)&&!sources.has(message.sender))sources.set(message.sender,sources.size);
    });
    sources.forEach((index,sender)=>node(`sender:${sender}`,'sender',sender,'记录值，不代表已登记 Agent',sender,agents.length+index,
      `消息来源记录 ${sender}；不代表已登记 Agent，不推断角色、子进程身份或在线状态。`));
    grouped.forEach((records,key)=>{
      const first=records[0];
      edge(`message:${key}`,`${agentIds.has(first.sender)?'agent':'sender'}:${first.sender}`,`role:${first.role_id}`,'message',`持久消息 ${records.length} 条`,
        records.map(message=>`${message.id}；${message.sender} → ${message.role_id}；${message.kind} / ${message.mode}；${new Date(message.created_at*1000).toLocaleString()}\n${message.content}`).join('\n\n'));
    });
    return {nodes,edges,descriptions};
  },[agents,roles,appointments,messages,now]);
  return <section className="organization-graph" aria-label="组织交互图">
    <h3>组织交互图</h3>
    <p className="hint">仅显示当前快照中的登记身份、未过期任职与持久消息；消息边代表保存记录，不证明发送已鉴权或实际交付。不推断在线或隐藏协作。任职到期自动退出有效连接，数据更新请用组织刷新。逐条消息见下方关系表。</p>
    <ul className="org-graph-legend" aria-label="关系线说明">
      <li><i className="org-line-appointment" aria-hidden="true"/>实线：有效任职</li>
      <li><i className="org-line-reserved" aria-hidden="true"/>点线：切换预留，非执行授权</li>
      <li><i className="org-line-message" aria-hidden="true"/>虚线：持久消息，箭头指向接收职责</li>
    </ul>
    <div className="org-graph-canvas" ref={canvas} onFocusCapture={event=>{
      const label=event.target.getAttribute('aria-label');
      const record=[...graph.descriptions].find(([,description])=>description===label);
      if(record)setSelected(record[0]);
    }}>
      <ReactFlow key={`${size}:${graph.nodes.map(node=>node.id).join('|')}`} nodes={graph.nodes} edges={graph.edges}
        fitView fitViewOptions={{maxZoom:1,padding:0.18}} minZoom={0.15} maxZoom={2}
        nodesDraggable={false} nodesConnectable={false} elementsSelectable
        onNodeMouseEnter={(_,node)=>setSelected(node.id)} onEdgeMouseEnter={(_,edge)=>setSelected(edge.id)}
        onNodeClick={(_,node)=>setSelected(node.id)} onEdgeClick={(_,edge)=>setSelected(edge.id)}
        onSelectionChange={({nodes,edges})=>{const item=nodes[0]??edges[0];if(item)setSelected(item.id);}}>
        <Background color="var(--graph-grid)" gap={24} size={1}/><Controls showInteractive={false}/>
      </ReactFlow>
    </div>
    {!graph.nodes.length&&<p>尚无职责或登记 Agent。先添加职责，再按需登记任职。</p>}
    <p className="hint">可拖动画布、缩放；用 Tab 聚焦节点或连接，Enter 选择并阅读详情。</p>
    <p className="org-graph-detail" aria-live="polite">{graph.descriptions.get(selected)??'悬停或选择节点、连接可查看记录详情；空缺职责仍保留队列和消息。'}</p>
  </section>;
}
