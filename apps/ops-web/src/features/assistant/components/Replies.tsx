import { cn } from "@/shared/lib/cn";
import { useSmoothText } from "../hooks/useAssistant";
import type { AssistantTurn } from "../state/assistantStore";

function Reply({
  text,
  streaming,
  className,
}: {
  text: string;
  streaming: boolean;
  className?: string;
}) {
  return (
    <p className={cn("m-0 whitespace-pre-wrap", className)}>
      {useSmoothText(text, streaming)}
    </p>
  );
}

export default function Replies({
  turn,
  className,
}: {
  turn: AssistantTurn;
  className?: string;
}) {
  return turn.parts.map(
    (part, index) =>
      part.kind === "text" && (
        <Reply
          key={index}
          text={part.text}
          className={className}
          streaming={
            turn.outcome === null &&
            index === turn.parts.length - 1 &&
            turn.connection.status === "connected"
          }
        />
      ),
  );
}
