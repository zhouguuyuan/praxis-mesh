export type MessageIdentity = {
  sender_agent_id?:string|null;
  sender_role_id?:string|null;
  sender_execution_id?:string|null;
  sender_appointment_id?:string|null;
};

// shows only the server-side historical execution identity, never guessed from the current assignment or raw sender label.
export function MessageIdentityDetails({message}:{message:MessageIdentity}) {
  if(!message.sender_agent_id||!message.sender_role_id||!message.sender_execution_id||!message.sender_appointment_id)
    return <small>Sender identity unverified; original sender label retained.</small>;
  return <small>Agent at send time:{message.sender_agent_id}; responsibility at send time:{message.sender_role_id}; execution:{message.sender_execution_id}; assignment:{message.sender_appointment_id}</small>;
}
