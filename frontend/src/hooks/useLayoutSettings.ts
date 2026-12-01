import { useState } from "react";


export const useLayoutSettings = () => {
    const [userMessages, setUserMessage] = useState<{ from: "user" | "ai"; text: string }[]>([]);
    const [receiveMessage, setReceiveMessage] = useState<{ from: "user" | "ai"; text: string }[]>([{from: "ai", text: "ЧаВо?"}]);
    const [isThinking, setIsThinking] = useState(false);

  return {
    isThinking,
    receiveMessage,
    userMessages,
  
    setIsThinking,
    setReceiveMessage,
    setUserMessage
  }
}
