import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, ReactFlow, MarkerType, Position } from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
import type { ProjectMap, Region } from './data';
import { formatTime, semanticRegions } from './data';

const exclusionLabels:Record<string,string>={legacy_installation:'旧框架部署目录',nested_repository:'独立子仓库',python_environment:'Python 安装环境',runtime_records:'运行记录与审计快照'};
export type ProjectView={view:'list'|'graph'|'table';semantic:boolean};
export function ProjectGraph({map, display, onDisplay, selected, onSelect, onConnect, connecting=false}: {
  display:ProjectView; onDisplay:(display:ProjectView)=>void;
  map: ProjectMap; selected?: string; onSelect: (region: Region) => void;
  onConnect?: (root:string)=>void; connecting?:boolean;
}) {
  const {view,semantic}=display;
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
    data:{label:<div className="region-node"><span>{region.path==='.'?'项目说明与配置':region.path}</span><small>{region.file_ids.length} 个文件{showSemantic?' · AI 分析':''}</small></div>},
    selected:selected===region.id,sourcePosition:Position.Right,targetPosition:Position.Left,style:{width:224},
  })),[regions,selected,showSemantic]);
  const edges:Edge[]=useMemo(()=>regions.flatMap(region=>region.dependencies.filter(id=>regions.some(candidate=>candidate.id===id)).map(id=>({
    id:`${region.id}:${id}`,source:region.id,target:id,markerEnd:{type:MarkerType.ArrowClosed},
    style:{stroke:'var(--graph-accent)',strokeWidth:2,strokeDasharray:showSemantic?'6 4':undefined},
    label:showSemantic?'AI 推断':undefined,
  }))),[regions,showSemantic]);
  const overview=map.overview;
  useEffect(()=>{
    // 切换到关系图时将画布滚入内容区，避免新增概况把节点挤到活动栏下面。
    if(view==='graph')canvas.current?.scrollIntoView({block:'nearest'});
  },[view,showSemantic]);
  return <>
    <section className="project-overview" aria-label="项目概况">
      <div className="project-overview-heading"><h2>{map.root.split('/').pop()} 的项目结构</h2><span>{map.discovery?.inventory_complete||map.status==='complete'?'目录结构已识别':'目录结构尚未全部识别'}</span></div>
      <p>{overview?.languages.length?overview.languages.join(' / '):'源码与项目配置'}，{overview?.file_count??map.physical.files.length} 个文件，{map.physical.regions.length} 个模块。{overview&&overview.test_file_count>0&&`发现 ${overview.test_file_count} 个测试文件。`}</p>
      <p className="hint">{map.discovery?.source==='git'?'遵循项目 Git 忽略规则，排除依赖、构建产物和独立安装。':'只读扫描本机文件，不执行项目命令。'}上次识别：{formatTime(map.generated_at)}</p>
      {map.discovery?.excluded.length? <details className="linked-projects"><summary>已排除 {map.discovery.excluded.length} 个非当前源码目录；子项目可单独接入</summary><p className="hint">独立仓库单独识别，不混入当前项目或读取其安装配置。</p><ul>{map.discovery.excluded.map(item=><li key={item.path}><code>{item.path}</code> — {exclusionLabels[item.reason]??'不属于当前源码范围'}{item.reason==='nested_repository'&&<button type="button" className="secondary-button" disabled={connecting||!onConnect} onClick={()=>onConnect?.(`${map.root}/${item.path}`)}>接入 {item.path}</button>}</li>)}</ul></details>:null}
      {!map.discovery?.policy_revision&&<p className="notice">此地图由旧版扫描器生成，请点击“一键识别项目”更新扫描范围。</p>}
      {map.status==='partial'&&<div role="status" className="notice">{map.discovery?.inventory_complete?'目录清单已完成；部分文件未提取代码细节，已保留它们的路径。':'目录清单尚未完成，不会据此判定未观测文件已删除。'}<details><summary>查看扫描限制</summary>{map.diagnostics?.map((item,index)=><p key={index}><code>{item.path}</code>：{({file_limit:'达到文件数量上限',entry_limit:'达到目录条目上限',inventory_limit:'仓库清单超过扫描预算',total_byte_limit:'达到读取大小上限',file_byte_limit:'单个文件过大',depth_limit:'目录层级过深',parse_error:'文件语法无法解析'} as Record<string,string>)[item.kind]??'文件不可读取或在扫描时发生变化'}</p>)}</details></div>}
      {overview&&<details className="project-entrypoints"><summary>启动与测试入口（只展示，不自动执行）</summary>{[...overview.entrypoints,...overview.test_commands].slice(0,12).map((entry,index)=><div key={index}><code>{entry.command??('path' in entry?entry.path:'')}</code><small>{entry.source??'项目源码'}</small></div>)}{!overview.entrypoints.length&&!overview.test_commands.length&&<p>配置中没有声明命令入口；可先浏览下面的模块文件。</p>}</details>}
    </section>
    <section className="graph-shell" aria-label="项目模块">
      <div className="section-toolbar"><div><strong>{showSemantic?'语义区划':'项目模块'}</strong><span className="muted">{allRegions.length} 个区域</span></div><div className="project-view-buttons">
        <button className="quiet-button" disabled={!inferred.length} aria-pressed={showSemantic} onClick={()=>{const next=showSemantic?map.physical.regions:inferred;onDisplay({view,semantic:!showSemantic});if(next[0])onSelect(next[0]);}}>{showSemantic?'物理结构':'语义区划'}</button>
        {(['list','graph','table'] as const).map(kind=><button key={kind} className="quiet-button" aria-pressed={view===kind} onClick={()=>onDisplay({view:kind,semantic})}>{{list:'模块列表',graph:'关系图',table:'表格视图'}[kind]}</button>)}
      </div></div>
      <label className="project-filter">查找模块<input aria-label="查找模块" value={filter} onChange={event=>setFilter(event.target.value)} placeholder="输入目录或职责名称"/></label>
      {showSemantic&&<p className="map-caveat">模型推断的职责区划与依赖，保留来源；它们不是已执行的运行关系。</p>}
      {view==='list'?<div className="project-modules">{regions.map(region=><button type="button" className={`project-module ${selected===region.id?'selected':''}`} key={region.id} onClick={()=>onSelect(region)}><strong>{region.path==='.'?'项目说明与配置':region.path}</strong><p>{region.responsibility??region.structure_summary??`${region.file_ids.length} 个已收录文件，点击查看文件和入口。`}</p><span>{region.file_ids.length} 个文件{region.entries.length>0&&` · ${region.entries.length} 个入口`}{region.tests.length>0&&` · ${region.tests.length} 个测试文件`}</span></button>)}</div>
      :view==='table'?<div className="table-wrap"><table><thead><tr><th>模块</th><th>文件</th><th>依赖模块</th><th>结构 / 职责</th></tr></thead><tbody>{regions.map(region=><tr key={region.id} onClick={()=>onSelect(region)} tabIndex={0} onKeyDown={event=>event.key==='Enter'&&onSelect(region)}><td>{region.path}</td><td>{region.file_ids.length}</td><td>{region.dependencies.map(id=>allRegions.find(r=>r.id===id)?.path??id).join('、')||'未发现跨模块引用'}</td><td>{region.responsibility??region.structure_summary??'点击模块查看已收录文件'}</td></tr>)}</tbody></table></div>
      :<div ref={canvas} className="graph-canvas" aria-label={showSemantic?'模型推断语义区划关系图':'项目区域静态依赖关系图'}><ReactFlow key={`${map.root}:${showSemantic}:${canvasSize}:${regions.map(region=>region.id).join(':')}`} nodes={nodes} edges={edges} fitView nodesDraggable={false} nodesConnectable={false} fitViewOptions={{maxZoom:1}} onNodeClick={(_,node)=>{const region=regions.find(r=>r.id===node.id);if(region)onSelect(region);}} minZoom={0.2} maxZoom={1.5}><Background color="var(--graph-grid)" gap={24} size={1}/><Controls showInteractive={false}/></ReactFlow></div>}
      {!regions.length&&<p className="empty-inline">{filter?'没有匹配的模块，请换一个关键词。':'尚未发现可展示的源码模块。'}</p>}
      <details className="project-evidence"><summary>数据来源与分析范围</summary><p>结构和引用来自本机文件分析，不是已执行的运行关系。AI 职责分析{inferred.length?'已有结果':'尚未运行'}；项目命令{map.operational.commands_executed?'已有执行记录':'未在扫描中执行'}。风险需要专项分析，不能由文件数量判断。</p></details>
    </section>
  </>;
}
