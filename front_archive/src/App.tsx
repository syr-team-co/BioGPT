import React from 'react';
import './App.scss';
import router from "./routers";
import { RouterProvider } from "react-router-dom";
import { ConfigProvider } from 'antd';
import enUS from 'antd/locale/en_US';


const App: React.FC = () => {

  return (
    <ConfigProvider locale={enUS}>
      <div className="App">
        <RouterProvider router={router} />
      </div>
    </ConfigProvider>
  );
}

export default App;
