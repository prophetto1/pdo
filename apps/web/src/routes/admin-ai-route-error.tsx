import { CircleAlert } from 'lucide-react'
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
import { APP_ROUTES } from '@/lib/app-routes'

export function AdminAiRouteErrorPage() {
  return (
    <main
      className="grid min-h-svh place-items-center bg-background p-4 text-foreground"
      data-admin-ai-route-status="error"
    >
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle><h1>Admin configuration error</h1></CardTitle>
          <CardDescription>
            The Admin configuration surface could not render this page.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Alert variant="destructive">
            <CircleAlert aria-hidden="true" />
            <AlertTitle>Page unavailable</AlertTitle>
            <AlertDescription>
              No configuration change was made. Reload the page or return Home.
            </AlertDescription>
          </Alert>
        </CardContent>
        <CardFooter className="flex flex-wrap gap-2">
          <Button asChild variant="outline">
            <Link to={APP_ROUTES.home}>Return to Home</Link>
          </Button>
          <Button onClick={() => window.location.reload()} type="button">
            Reload
          </Button>
        </CardFooter>
      </Card>
    </main>
  )
}
