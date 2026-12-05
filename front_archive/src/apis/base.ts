import axios, {InternalAxiosRequestConfig} from "axios";
import type { AxiosInstance, AxiosRequestConfig, AxiosResponse } from "axios";
import { message } from "antd";

/**
 * 后端接口返回结构
 * */
export type ResponseResult<T = any> = {
  code: number;
  msg: string;
  data: T;
};

// 导出Request类，可以用来自定义传递配置来创建实例
export class Request {
  // axios 实例
  instance: AxiosInstance;
  // 基础配置，url和超时时间
  baseConfig: AxiosRequestConfig = {
    // API call sites already include the /api prefix (for example /api/chat/list).
    // Keeping baseURL empty avoids generating /api/api/... after rebuilds.
    baseURL: '',
    timeout: 1500000
  };

  constructor(config: AxiosRequestConfig) {
    // 使用axios.create创建axios实例
    this.instance = axios.create(Object.assign(this.baseConfig, config));

    // 请求拦截器
    this.instance.interceptors.request.use(
      (config: InternalAxiosRequestConfig) => {
        // 白名单接口不带token
        if (config.url === "/user/login") {
          return config
        }
        // 一般会请求拦截里面加token，用于后端的验证
        const token = localStorage.getItem("token") as string
        if(token) {
          // config.headers!.Authorization = token;
          config.headers['token'] = token
        }

        return config;
      },
      (err: any) => {
        // 请求错误，这里可以用全局提示框进行提示
        return Promise.reject(err);
      }
    );

    // 响应拦截器
    this.instance.interceptors.response.use(
      (res: AxiosResponse) => {
        console.log('==> lanjieqi',res)
        // 直接返回res，当然你也可以只返回res.data
        const responseResult = res.data
        // 定制修改
        if (responseResult?.code === 200 || res?.config?.url === '/api/user-login') {
          if (responseResult?.code === 401) {
            message.error(responseResult?.msg)
          }
          return responseResult
        }
        // 请求失败码特殊处理
        switch (responseResult?.code) {
          case 401:
            message.destroy()
            message.error(responseResult?.msg).then(res => {
              sessionStorage.setItem("redirect_url", window.location.pathname)
              window.location.href=""
            })
            break
          case 500:
            message.destroy()
            message.error(responseResult?.msg || "Service unavailable. Please try again later.")
            break
        }
        // 系统如果有自定义code也可以在这里处理
        // return Promise.reject(responseResult?.msg || `接口报错`);
      },
      (err: any) => {
        console.log("=====> erre", err)
        if (err?.config?.url?.startsWith("/api/files/preview")) {
          message.destroy()
          err.response?.data?.msg !== "File not found" && message.error(err.response?.data?.msg || "Service unavailable. Please try again later.")
          window.location.href = '/file'
          return Promise.reject(err.response)
        }
        // 这里用来处理http常见错误，进行全局提示。
        // 不要在全局拦截器里把普通接口错误强制跳转到 /error：
        // BioLab 初始化/轮询中的一个后台接口失败时，整页跳走会让用户误以为自动切到了 Task Studio。
        const status = err?.response?.status;
        let _message = "";
        switch (status) {
          case 400:
            _message = "Bad request (400)";
            break;
          case 401:
            _message = "Unauthorized. Please sign in again (401)";
            // 这里可以做清_空storage并跳转到登录页的操作
            break;
          case 403:
            _message = "Access denied (403)";
            break;
          case 404:
            _message = "Not found (404)";
            break;
          case 408:
            _message = "Request timed out (408)";
            break;
          case 500:
            _message = "Server error (500)";
            break;
          case 501:
            _message = "Not implemented (501)";
            break;
          case 502:
            _message = "Bad gateway (502)";
            break;
          case 503:
            _message = "Service unavailable (503)";
            break;
          case 504:
            _message = "Gateway timeout (504)";
            break;
          case 505:
            _message = "HTTP version not supported (505)";
            break;
          default:
            _message = status ? `Connection error (${status})!` : "Network connection error";
        }

        message.destroy()
        message.error(err?.response?.data?.msg || _message || "Service unavailable. Please try again later.")


        // const maxAttempts = 3;
        // const attemptKey = 'BioGPT___refreshAttempt';
        // const timeKey = 'BioGPT___lastRefreshTime';
        // // 获取当前时间戳
        // const now = Date.now();
        // // 从localStorage中获取刷新尝试次数和最后一次刷新时间
        // // @ts-ignore
        // let refreshAttempt = parseInt(localStorage.getItem(attemptKey), 10) || 0;
        // // @ts-ignore
        // let lastRefreshTime = parseInt(localStorage.getItem(timeKey), 10) || 0;

        // // 检查是否在5分钟内
        // if (now - lastRefreshTime < 5 * 60 * 1000 || (refreshAttempt === 0 && lastRefreshTime === 0)) {
        //   // 检查尝试次数
        //   if (refreshAttempt > maxAttempts) {
        //     window.location.href = '/error'
        //     message.destroy()
        //     message.warning('已达到最大尝试次数，5分钟内不再尝试刷新。');
        //     return;
        //   }
        //   else {
        //     message.destroy()
        //     message.error(_message + ', 3s后将自动刷新重试~', 3)
        //     console.log('refreshAttempt', refreshAttempt)
        //     setTimeout(() => {
        //       refreshAttempt += 1
        //       localStorage.setItem(attemptKey, String(refreshAttempt))
        //       localStorage.setItem(timeKey, now.toString())
        //       window.location.reload()
        //     }, 3000)
        //   }
        // } else {
        //   message.destroy()
        //   message.error(_message + ', 3s后将自动刷新重试', 3)
        //   // 重置尝试次数和时间戳
        //   localStorage.setItem(attemptKey, '0');
        //   localStorage.setItem(timeKey, now.toString());
        //   setTimeout(() => {
        //     window.location.reload()
        //   },3000)
        // }
        // 这里是AxiosError类型，所以一般我们只reject我们需要的响应即可
        return Promise.reject(err.response);
      }
    );
  }

  // 定义请求方法
  public request(config: AxiosRequestConfig): Promise<AxiosResponse> {
    return this.instance.request(config);
  }

  public get<T = any>(
    url: string,
    config?: AxiosRequestConfig
  ): Promise<ResponseResult<T>> {
    return this.instance.get(url, config);
  }

  public post<T = any>(
    url: string,
    data?: any,
    config?: AxiosRequestConfig
  ): Promise<ResponseResult<T>> {
    return this.instance.post(url, data, config);
  }

  public put<T = any>(
    url: string,
    data?: any,
    config?: AxiosRequestConfig
  ): Promise<ResponseResult<T>> {
    return this.instance.put(url, data, config);
  }

  public delete<T = any>(
    url: string,
    config?: AxiosRequestConfig
  ): Promise<ResponseResult<T>> {
    return this.instance.delete(url, config);
  }

  /**
   * 上传表单数据, 自动设置Content-Type为multipart/form-data
   * @param url
   * @param data
   * @param config
   */
  public postForm<T = any>(
    url: string,
    data?: any,
    config?: AxiosRequestConfig
  ): Promise<ResponseResult<T>> {
    return this.instance.postForm(url, data, config);
  }
}

// 默认导出Request实例
export default new Request({})
