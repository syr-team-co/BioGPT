// @ts-ignore
import FakeProgress from "fake-progress";
import { useRef, useState } from "react";

type UseProgressReturn = [
  progress: number,
  start: () => void,
  finish: () => void
];

let timer: ReturnType<typeof setInterval> | undefined
const useProgress = (): UseProgressReturn => {

  let p = new FakeProgress({
    timeConstant : 15000,
  });

  const [progress, setProgress] = useState(0)

  const start = () => {
    p.progress = 0
    setProgress(0)
    p.start()
    timer = setInterval(() => {
      setProgress(parseInt(String(p.progress * 100)))
    }, 66)
  }

  const finish = () => {
    if (timer) {
      clearInterval(timer);
      timer = undefined; // 清理后设置 timer 为 undefined
    }
    p.stop()
    p.end();
    setProgress(0)
  };



  return [progress, start, finish]
}

export default useProgress
