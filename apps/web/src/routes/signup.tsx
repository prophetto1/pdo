import { Navigate } from 'react-router'

import { APP_ROUTES } from '@/lib/app-routes'

export default function SignupPage() {
  return <Navigate to={APP_ROUTES.login} replace />
}
