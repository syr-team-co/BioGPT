import { Navigate } from "react-router-dom";

const RedirectPageComponent: React.FC = () => <Navigate to={'/'} replace={true}/>

export default RedirectPageComponent