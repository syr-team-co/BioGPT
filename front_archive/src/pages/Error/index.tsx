import React, { useState } from 'react';
import axios from 'axios';
import { Result, Button } from 'antd';
import { useNavigate } from 'react-router';

const Error: React.FC = () => {

//   const getRemainingMinutes = () => {
//     const storedTimestamp = localStorage.getItem('BioGPT___lastRefreshTime');
//     if (!storedTimestamp) return null;
//     const expirationTime = parseInt(storedTimestamp, 10);
//     const currentTime = new Date().getTime();
//     const remainingTime = 5*1000*60 - (currentTime - expirationTime);
//     if (remainingTime <= 0) return "0"
//     return Math.ceil(remainingTime / (1000 * 60)).toString();
//   }
  const [loading, setLoading] = useState(false)
  const [ok, setOk] = useState(false)
  const navigate = useNavigate()
  const handleServerRestart = async () => {
    setLoading(true)
    const res = await axios.post('/os/restart')
    setTimeout(() => {
        setLoading(false)
        setOk(true)
    }, 10000)
  }

  return (
    <div style={{display: "flex", justifyContent: "center", alignItems: "center", height: "90%", width: "100%"}}>
      <Result
        status="500"
        title="Error Occurred"
        subTitle="Please try restarting the server or contact the developer"
        extra={[
            <Button type="primary" key="console" onClick={handleServerRestart} loading={loading}>
              { loading ? 'Restarting' : ok ? 'Restart Success' : 'Restart Server' }
            </Button>,
          ]}
      />
    </div>
  )
};

export default Error;