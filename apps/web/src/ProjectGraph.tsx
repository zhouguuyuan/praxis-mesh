import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, ReactFlow, MarkerType, Position } from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
import type { ProjectMap, Region } from './data';
import { formatTime, semanticRegions } from './data';

const exclusionLabels:Record<string,string>={legacy_installation:'Legacy framework installation',nested_repository:'Standalone nested repository',python_environment:'Python environment',runtime_records:'Run records and audit snapshots'};
export function ProjectGraph({map, selected, onSelect, onConnect, connecting=false}: {
  map: ProjectMap; selected?: string; onSelect: (region: Region) => void;
  onConnect?: (root:string)=>void; connecting?:boolean;
}) {
  const [view,setView]=useState<'list'|'graph'|'table'>('list');
  const [semantic,setSemantic]=useState(false);
  const [filter,setFilter]=useState('');
  const canvas=useRef<HTMLDivElement>(null);
  const [canvasSize,setCanvasSize]=useState('');
  useEffect(()=>{
    if(!canvas.current)return;
    const observer=new ResizeObserver(([entry])=>{
      const {width,height}=entry.contentRect;
      if(width>0&&height>0)setCanvasSize(`${Math.round(width)}x${Math.round(height)}`);
    });
    observer.observe(canvas.current);
    return()=>observer.disconnect();
  },[view]);
  const inferred=useMemo(()=>semanticRegions(map),[map]);
  const showSemantic=semantic&&inferred.length>0;
  const allRegions=showSemantic?inferred:map.physical.regions;
  const regions=allRegions.filter(region=>`${region.path} ${region.responsibility??''} ${region.structure_summary??''}`.toLowerCase().includes(filter.toLowerCase()));
  const nodes:Node[]=useMemo(()=>regions.map((region,index)=>({
    id:region.id,position:{x:(index%3)*270,y:Math.floor(index/3)*145},
    data:{label:<div className="region-node"><span>{region.path==='.'?'Project documentation and configuration':region.path}</span><small>{region.file_ids.length} files{showSemantic?' · AI analysis':''}</small></div>},
    selected:selected===region.id,sourcePosition:Position.Right,targetPosition:Position.Left,style:{width:224},
  })),[regions,selected,showSemantic]);
  const edges:Edge[]=useMemo(()=>regions.flatMap(region=>region.dependencies.filter(id=>regions.some(candidate=>candidate.id===id)).map(id=>({
    id:`${region.id}:${id}`,source:region.id,target:id,markerEnd:{type:MarkerType.ArrowClosed},
    style:{stroke:'var(--graph-accent)',strokeWidth:2,strokeDasharray:showSemantic?'6 4':undefined},
    label:showSemantic?'AI inference':undefined,
  }))),[regions,showSemantic]);
  const overview=map.overview;
  useEffect(()=>{
    // When switching to the graph, scroll the canvas into the content area so new summaries do not push nodes below the activity bar.
    if(view==='graph')canvas.current?.scrollIntoView({block:'nearest'});
  },[view,showSemantic]);
  return <>
    <section className="project-overview" aria-label="Project overview">
      <div className="project-overview-heading"><h2>{map.root.split('/').pop()} project structure</h2><span>{map.discovery?.inventory_complete||map.status==='complete'?'Directory structure identified':'Directory structure not fully identified'}</span></div>
      <p>{overview?.languages.length?overview.languages.join(' / '):'Source and project configuration'}, {overview?.file_count??map.physical.files.length} files,{map.physical.regions.length} modules.{overview&&overview.test_file_count>0&&`Found ${overview.test_file_count} test files.`}</p>
      <p className="hint">{map.discovery?.source==='git'?'Follows the project’s Git ignore rules and excludes dependencies, build outputs and standalone installs.':'Read-only local scan; project commands are not executed.'}Last scanned:{formatTime(map.generated_at)}</p>
      {map.discovery?.excluded.length? <details className="linked-projects"><summary>Excluded {map.discovery.excluded.length} non-source directories; subprojects can be connected separately</summary><p className="hint">Standalone repositories are scanned separately, without mixing into the current project or reading its install configuration.</p><ul>{map.discovery.excluded.map(item=><li key={item.path}><code>{item.path}</code> — {exclusionLabels[item.reason]??'Outside the current source scope'}{item.reason==='nested_repository'&&<button type="button" className="secondary-button" disabled={connecting||!onConnect} onClick={()=>onConnect?.(`${map.root}/${item.path}`)}>Connect {item.path}</button>}</li>)}</ul></details>:null}
      {!map.discovery?.policy_revision&&<p className="notice">This map was produced by an older scanner; click “Scan project” to update the scan scope.</p>}
      {map.status==='partial'&&<div role="status" className="notice">{map.discovery?.inventory_complete?'The file inventory is complete; code details were not extracted from some files, but their paths are kept.':'The file inventory is incomplete; unobserved files are not assumed deleted.'}<details><summary>View scan limits</summary>{map.diagnostics?.map((item,index)=><p key={index}><code>{item.path}</code>: {({file_limit:'File count limit reached',entry_limit:'Directory entry limit reached',inventory_limit:'Repository inventory exceeds scan budget',total_byte_limit:'Read size limit reached',file_byte_limit:'File too large',depth_limit:'Directory nesting too deep',parse_error:'File syntax could not be parsed'} as Record<string,string>)[item.kind]??'File unreadable or changed during scan'}</p>)}</details></div>}
      {overview&&<details className="project-entrypoints"><summary>Start and test entry points (display only; never run automatically)</summary>{[...overview.entrypoints,...overview.test_commands].slice(0,12).map((entry,index)=><div key={index}><code>{entry.command??('path' in entry?entry.path:'')}</code><small>{entry.source??'Project source'}</small></div>)}{!overview.entrypoints.length&&!overview.test_commands.length&&<p>No command entry is declared in the configuration; browse the module files below first.</p>}</details>}
    </section>
    <section className="graph-shell" aria-label="Project modules">
      <div className="section-toolbar"><div><strong>{showSemantic?'Semantic regions':'Project modules'}</strong><span className="muted">{allRegions.length} regions</span></div><div className="project-view-buttons">
        <button className="quiet-button" disabled={!inferred.length} aria-pressed={showSemantic} onClick={()=>{const next=showSemantic?map.physical.regions:inferred;setSemantic(!showSemantic);if(next[0])onSelect(next[0]);}}>{showSemantic?'Physical structure':'Semantic regions'}</button>
        {(['list','graph','table'] as const).map(kind=><button key={kind} className="quiet-button" aria-pressed={view===kind} onClick={()=>setView(kind)}>{{list:'Module list',graph:'Graph',table:'Table view'}[kind]}</button>)}
      </div></div>
      <label className="project-filter">Find module<input aria-label="Find module" value={filter} onChange={event=>setFilter(event.target.value)} placeholder="Enter a directory or responsibility name"/></label>
      {showSemantic&&<p className="map-caveat">Model-inferred responsibility regions and dependencies, with sources kept; they are not executed runtime relationships.</p>}
      {view==='list'?<div className="project-modules">{regions.map(region=><button type="button" className={`project-module ${selected===region.id?'selected':''}`} key={region.id} onClick={()=>onSelect(region)}><strong>{region.path==='.'?'Project documentation and configuration':region.path}</strong><p>{region.responsibility??region.structure_summary??`${region.file_ids.length} indexed files; click to view files and entry points.`}</p><span>{region.file_ids.length} files{region.entries.length>0&&` · ${region.entries.length} entry points`}{region.tests.length>0&&` · ${region.tests.length} test files`}</span></button>)}</div>
      :view==='table'?<div className="table-wrap"><table><thead><tr><th>Module</th><th>File</th><th>Dependencies</th><th>Structure / responsibility</th></tr></thead><tbody>{regions.map(region=><tr key={region.id} onClick={()=>onSelect(region)} tabIndex={0} onKeyDown={event=>event.key==='Enter'&&onSelect(region)}><td>{region.path}</td><td>{region.file_ids.length}</td><td>{region.dependencies.map(id=>allRegions.find(r=>r.id===id)?.path??id).join(', ')||'No cross-module references found'}</td><td>{region.responsibility??region.structure_summary??'Click a module to view indexed files'}</td></tr>)}</tbody></table></div>
      :<div ref={canvas} className="graph-canvas" aria-label={showSemantic?'Model-inferred semantic region graph':'Static project region dependency graph'}><ReactFlow key={`${map.root}:${showSemantic}:${canvasSize}:${regions.map(region=>region.id).join(':')}`} nodes={nodes} edges={edges} fitView nodesDraggable={false} nodesConnectable={false} fitViewOptions={{maxZoom:1}} onNodeClick={(_,node)=>{const region=regions.find(r=>r.id===node.id);if(region)onSelect(region);}} minZoom={0.2} maxZoom={1.5}><Background color="var(--graph-grid)" gap={24} size={1}/><Controls showInteractive={false}/></ReactFlow></div>}
      {!regions.length&&<p className="empty-inline">{filter?'No matching modules; try another keyword.':'No displayable source modules found yet.'}</p>}
      <details className="project-evidence"><summary>Data sources and analysis scope</summary><p>Structure and references come from local file analysis, not executed runtime relationships. AI responsibility analysis{inferred.length?'Results available':'Not run yet'}; project commands{map.operational.commands_executed?'Execution records available':'Not executed during scan'}. Risk requires dedicated analysis; file counts do not establish it.</p></details>
    </section>
  </>;
}
