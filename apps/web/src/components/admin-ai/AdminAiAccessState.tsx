import { CircleAlert, ShieldX } from 'lucide-react'
import { Link } from 'react-router'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { aiSettingsReturn, type AiSettingsOrigin } from '@/lib/admin-ai-routes'

type AdminAiAccessStateProps =
  | { kind: 'checking' }
  | { kind: 'denied'; origin?: AiSettingsOrigin | null }
  | { kind: 'error'; onRetry: () => void; origin?: AiSettingsOrigin | null }

export function AdminAiAccessState(props: AdminAiAccessStateProps) {
  if (props.kind === 'checking') {
    return (
      <main
        className="grid min-h-svh place-items-center bg-background p-4 text-foreground"
        data-admin-ai-access-state="checking"
      >
        <Card className="w-full max-w-md">
          <CardHeader>
            <CardTitle><h1>Checking Admin access</h1></CardTitle>
            <CardDescription>
              Confirming the signed-in local runtime for this session.
            </CardDescription>
          </CardHeader>
          <CardContent className="grid gap-3">
            <Skeleton className="h-4 w-4/5" />
            <Skeleton className="h-4 w-3/5" />
          </CardContent>
        </Card>
      </main>
    )
  }

  const destination = aiSettingsReturn(props.origin ?? null)
  const returnLink = <Button asChild variant="outline">
    <Link to={destination.href} state={{ returnFromAiSettings: true }}>{destination.label}</Link>
  </Button>
  if (props.kind === 'denied') {
    return (
      <main
        className="grid min-h-svh place-items-center bg-background p-4 text-foreground"
        data-admin-ai-access-state="denied"
      >
        <Card className="w-full max-w-md">
          <CardHeader>
            <CardTitle><h1>Admin access required</h1></CardTitle>
            <CardDescription>
              This configuration house is available only to the signed-in local runtime.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Alert>
              <ShieldX aria-hidden="true" />
              <AlertTitle>Access not granted</AlertTitle>
              <AlertDescription>
                This request is not coming from the signed-in local runtime.
              </AlertDescription>
            </Alert>
          </CardContent>
          <CardFooter>
            {returnLink}
          </CardFooter>
        </Card>
      </main>
    )
  }

  return (
    <main
      className="grid min-h-svh place-items-center bg-background p-4 text-foreground"
      data-admin-ai-access-state="error"
    >
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle><h1>Admin access unavailable</h1></CardTitle>
          <CardDescription>
            PDO could not verify the local-runtime boundary for this session.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Alert variant="destructive">
            <CircleAlert aria-hidden="true" />
            <AlertTitle>Verification failed</AlertTitle>
            <AlertDescription>
              No Admin content was opened. Retry the access check when the local API is ready.
            </AlertDescription>
          </Alert>
        </CardContent>
        <CardFooter className="gap-2">
          {returnLink}
          <Button onClick={props.onRetry} type="button">
            Try again
          </Button>
        </CardFooter>
      </Card>
    </main>
  )
}
