import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, ReactFlow, MarkerType, Position } from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
import type { ProjectMap, Region } from './data';
import { formatTime, semanticRegions } from './data';

export function ProjectGraph({map, selected, onSelect}: {
  map: ProjectMap; selected?: string; onSelect: (region: Region) => void;
}) {
  const [table, setTable] = useState(false);
  const [semantic, setSemantic] = useState(false);
  const canvas = useRef<HTMLDivElement>(null);
  const [canvasSize,setCanvasSize] = useState('');
  useEffect(()=>{
    if(!canvas.current)return;
    // fitView 是初始布局；画布实际缩放时重建视图，不沿用旧的桌面变换。
    const observer=new ResizeObserver(([entry])=>{
      const {width,height}=entry.contentRect;
      if(width>0&&height>0)setCanvasSize(`${Math.round(width)}x${Math.round(height)}`);
    });
    observer.observe(canvas.current);
    return()=>observer.disconnect();
  },[table]);
  const inferred = useMemo(() => semanticRegions(map), [map]);
  const showSemantic = semantic && inferred.length > 0;
  const regions = showSemantic ? inferred : map.physical.regions;
  const nodes: Node[] = useMemo(() => regions.map((region, index) => ({
    id: region.id,
    position: {x: (index % 3) * 270, y: Math.floor(index / 3) * 155},
    data: {label: <div className="region-node">
      <span>{region.path === '.' ? '项目入口' : region.path}</span>
      <small>{region.file_ids.length} 个文件 · {region.understanding === 'unknown' ? '职责待分析' : region.understanding === 'model_inferred' ? '模型推断，未验证' : region.understanding}</small>
    </div>},
    selected: selected === region.id,
    sourcePosition: Position.Right, targetPosition: Position.Left,
    style: {width: 224},
  })), [regions, selected]);
  const edges: Edge[] = useMemo(() => regions.flatMap(region =>
    region.dependencies.filter(id => regions.some(candidate => candidate.id === id)).map(id => ({
      id: `${region.id}:${id}`, source: region.id, target: id,
      markerEnd: {type: MarkerType.ArrowClosed},
      style: {stroke: 'var(--graph-accent)', strokeWidth: 2, strokeDasharray: showSemantic ? '6 4' : undefined},
      label: showSemantic ? '模型推断' : undefined,
    }))), [regions, showSemantic]);
  return <section className="graph-shell">
    <div className="section-toolbar">
      <div><strong>{showSemantic ? '语义区划' : '项目区域'}</strong><span className="muted">{regions.length} 个区域</span></div>
      <button className="quiet-button" disabled={!inferred.length} aria-pressed={showSemantic}
        onClick={() => {const next = showSemantic ? map.physical.regions : inferred; setSemantic(!showSemantic); if (next[0]) onSelect(next[0]);}}>{showSemantic ? '物理结构' : '语义区划'}</button>
      <button className="quiet-button" onClick={() => setTable(!table)}>{table ? '关系图' : '表格视图'}</button>
    </div>
    <p className="map-caveat">{showSemantic ? '模型推断的职责区划与依赖，未经过运行验证；虚线不代表静态分析结论。' : '静态依赖候选，不代表已执行或已验证的运行关系。'}扫描于 {formatTime(map.generated_at)}；当前新鲜度未知。{!inferred.length && ' 尚无模型语义区划。'}</p>
    {table ? <div className="table-wrap"><table><thead><tr><th>区域</th><th>文件</th><th>依赖区域</th><th>职责认知</th></tr></thead>
      <tbody>{regions.map(region => <tr key={region.id} onClick={() => onSelect(region)} tabIndex={0}
        onKeyDown={event => event.key === 'Enter' && onSelect(region)}>
        <td>{region.path}</td><td>{region.file_ids.length}</td><td>{region.dependencies.map(id => regions.find(r => r.id === id)?.path ?? id).join('、') || '未提取到'}</td>
        <td>{region.responsibility ?? '未知'}</td></tr>)}</tbody></table></div>
    : <div ref={canvas} className="graph-canvas" aria-label={showSemantic ? '模型推断语义区划关系图' : '项目区域静态依赖关系图'}>
      <ReactFlow key={`${map.root}:${showSemantic}:${canvasSize}:${regions.map(region=>region.id).join(':')}`} nodes={nodes} edges={edges} fitView nodesDraggable={false}
        nodesConnectable={false} fitViewOptions={{maxZoom:1}} onNodeClick={(_, node) => {const region = regions.find(r => r.id === node.id); if (region) onSelect(region);}}
        minZoom={0.2} maxZoom={1.5}>
        <Background color="var(--graph-grid)" gap={24} size={1}/><Controls showInteractive={false}/>
      </ReactFlow>
    </div>}
    {map.status === 'partial' && <p className="notice">扫描受预算或文件变化限制，只显示实际扫描到的结构；未观测文件不能被视为删除。</p>}
  </section>;
}
