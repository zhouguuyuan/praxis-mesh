export type MessageIdentity = {
  sender_agent_id?:string|null;
  sender_role_id?:string|null;
  sender_execution_id?:string|null;
  sender_appointment_id?:string|null;
};

// 只显示服务端的历史执行身份，不从当前任职或原始sender标签猜测。
export function MessageIdentityDetails({message}:{message:MessageIdentity}) {
  if(!message.sender_agent_id||!message.sender_role_id||!message.sender_execution_id||!message.sender_appointment_id)
    return <small>发送身份未核实；保留原始发送者标签。</small>;
  return <small>发送时 Agent：{message.sender_agent_id}；发送时职责：{message.sender_role_id}；执行：{message.sender_execution_id}；任职：{message.sender_appointment_id}</small>;
}
