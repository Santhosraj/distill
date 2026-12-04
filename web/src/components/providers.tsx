"use client";

import { ThemeProvider } from "next-themes";
import { MotionConfig } from "motion/react";
import type { ReactNode } from "react";
import { SWRConfig } from "swr";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";

export function Providers({ children }: { children: ReactNode }) {
  return (
    <ThemeProvider attribute="class" defaultTheme="system" enableSystem disableTransitionOnChange>
      <MotionConfig reducedMotion="user">
        <SWRConfig value={{ shouldRetryOnError: (e) => !(e && typeof e === "object" && "status" in e && Number(e.status) < 500) }}>
          <TooltipProvider delay={250}>
            {children}
            <Toaster position="bottom-right" richColors />
          </TooltipProvider>
        </SWRConfig>
      </MotionConfig>
    </ThemeProvider>
  );
}
