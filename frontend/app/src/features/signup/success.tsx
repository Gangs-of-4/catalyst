import { AlertCircle, CheckCircle2, Clock } from "lucide-react";
import { Link } from "react-router";

import { type RejectedLine, RejectedLines } from "@/components/rejected-lines";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";

import type { AgentState, Template } from "./model";

type SuccessProps = {
  businessName: string;
  publicId: string;
  template: Template;
  agent: AgentState;
  rejected: RejectedLine[];
};

const AGENT: Record<AgentState, { badge: "success" | "neutral" | "destructive"; label: string; text: string }> = {
  updated: {
    badge: "success",
    label: "Voice agent ready",
    text: "Your front desk already knows your hours, address and services, and answers in Hindi, English or Hinglish.",
  },
  not_configured: {
    badge: "neutral",
    label: "Voice agent not switched on yet",
    text: "Your details are saved. The voice agent will use them as soon as it's switched on for your business.",
  },
  failed: {
    badge: "destructive",
    label: "Voice agent not set up yet",
    text: "Your business is saved, but we couldn't set up the voice agent just now. You can try again later; nothing you entered is lost.",
  },
};

/**
 * Shown after a successful signup. The owner is already logged in (the session cookie is set).
 * Offers the test page (talk to the agent) and the home page.
 */
export function SignupSuccess({ businessName, publicId, template, agent, rejected }: SuccessProps) {
  const a = AGENT[agent];
  const Icon = agent === "updated" ? CheckCircle2 : agent === "failed" ? AlertCircle : Clock;
  return (
    <Card role="status" aria-live="polite">
      <CardHeader className="gap-3">
        <span className="flex size-11 items-center justify-center rounded-full bg-success-soft">
          <CheckCircle2 aria-hidden className="size-6 text-success" />
        </span>
        <CardTitle className="text-[28px] font-semibold leading-tight tracking-tight">
          {businessName} is set up
        </CardTitle>
        <CardDescription className="text-base">
          Your {template.label.toLowerCase()} account is ready and you&apos;re logged in.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Badge variant={a.badge}>
          <Icon aria-hidden /> {a.label}
        </Badge>
        <p className="text-body">{a.text}</p>
        <RejectedLines lines={rejected}>
          <p>
            Everything else is saved. You can write {rejected.length === 1 ? "it" : "them"} differently in{" "}
            <Link to="/settings" className="font-medium underline underline-offset-4">
              Settings
            </Link>
            , under &ldquo;Your own instructions&rdquo;.
          </p>
        </RejectedLines>
      </CardContent>
      <CardFooter className="flex-wrap">
        <Button asChild>
          <Link to={`/b/${encodeURIComponent(publicId)}/try`}>Talk to your front desk</Link>
        </Button>
        <Button asChild variant="outline">
          <Link to="/home">Go to your home page</Link>
        </Button>
      </CardFooter>
    </Card>
  );
}
