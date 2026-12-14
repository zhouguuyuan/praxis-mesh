import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, MarkerType, Position, ReactFlow } from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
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
          <span>{kind==='agent'?'Registered Agent':kind==='role'?'Responsibility':'Message source record'}</span>
          <strong>{name}</strong><span>{summary}</span><small>{recordId}</small>
        </div>}});
    }
    agents.forEach((agent,index)=>node(`agent:${agent.id}`,'agent',agent.runtime,
      `${agent.lifecycle} / ${agent.work_status}`,agent.id,index,
      `Registered Agent ${agent.id}; Runtime ${agent.runtime}; lifecycle ${agent.lifecycle}; work status ${agent.work_status}. Registration does not prove current online status.`));
    roles.forEach((role,index)=>{
      const active=current.filter(item=>item.role_id===role.id&&item.status==='active').length;
      const reserved=current.filter(item=>item.role_id===role.id&&item.status==='switching').length;
      const vacancy=role.status==='active'?Math.max(0,role.capacity-active-reserved):0;
      const summary=`Active assignments ${active}/${role.capacity}${reserved?`; switch reservations ${reserved} (not authorization)`:''}${vacancy?`; vacancies ${vacancy}`:''}${role.status!=='active'?`; ${role.status}`:''}`;
      node(`role:${role.id}`,'role',role.name,summary,role.id,index,`Responsibility ${role.name}; ${summary}; ${role.id}`);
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
      edge(`appointment:${item.id}`,`agent:${item.agent_id}`,`role:${item.role_id}`,reserved?'reserved':'appointment',reserved?'Switch reservation (not authorization)':'Active assignment',
        `${reserved?'Switch reservation pending cleanup, not execution authorization':'Active assignment'}; Agent ${item.agent_id} → Responsibility ${item.role_id}; generation ${item.token}; expires ${new Date(item.expires_at*1000).toLocaleString()}; ${item.id}`);
    });
    const sources=new Map<string,number>();
    const grouped=new Map<string,GraphMessage[]>();
    messages.forEach(message=>{
      if(!message.role_id||!roleIds.has(message.role_id))return;
      const key=JSON.stringify([message.sender,message.role_id]);
      grouped.set(key,[...(grouped.get(key)??[]),message]);
      if(!agentIds.has(message.sender)&&!sources.has(message.sender))sources.set(message.sender,sources.size);
    });
    sources.forEach((index,sender)=>node(`sender:${sender}`,'sender',sender,'Recorded value; not a registered Agent',sender,agents.length+index,
      `Message source record ${sender}; this does not represent a registered Agent, and roles, subprocess identity and online status are not inferred.`));
    grouped.forEach((records,key)=>{
      const first=records[0];
      edge(`message:${key}`,`${agentIds.has(first.sender)?'agent':'sender'}:${first.sender}`,`role:${first.role_id}`,'message',`Persistent messages ${records.length} entries`,
        records.map(message=>`${message.id}; ${message.sender} → ${message.role_id}; ${message.kind} / ${message.mode}; ${new Date(message.created_at*1000).toLocaleString()}\n${message.content}`).join('\n\n'));
    });
    return {nodes,edges,descriptions};
  },[agents,roles,appointments,messages,now]);
  return <section className="organization-graph" aria-label="Organization interaction graph">
    <h3>Organization interaction graph</h3>
    <p className="hint">Shows only registered identities, unexpired assignments and persisted messages in the current snapshot; a message edge represents a saved record and does not prove the send was authenticated or actually delivered. Online status and hidden collaboration are not inferred. Expired assignments leave the active connections automatically; use the organization refresh to update data. Individual messages are listed in the relationship table below.</p>
    <ul className="org-graph-legend" aria-label="Relationship legend">
      <li><i className="org-line-appointment" aria-hidden="true"/>Solid: active assignment</li>
      <li><i className="org-line-reserved" aria-hidden="true"/>Dotted: switch reservation, not execution authorization</li>
      <li><i className="org-line-message" aria-hidden="true"/>Dashed: persistent message, arrow points to receiving responsibility</li>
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
    {!graph.nodes.length&&<p>No responsibilities or registered Agents yet. Add responsibilities first, then register assignments as needed.</p>}
    <p className="hint">Drag and zoom the canvas; use Tab to focus a node or connection and Enter to select it and read details.</p>
    <p className="org-graph-detail" aria-live="polite">{graph.descriptions.get(selected)??'Hover over or select a node or connection to see record details; vacant responsibilities keep their queues and messages.'}</p>
  </section>;
}
