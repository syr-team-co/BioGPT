//rem等比适配配置文件
(function () {
    let originalClientWidth = 1792; // 记录原始屏幕宽度


    function setRem() {
      //基准大小
      const baseSize = 100;
      //当前页面宽度相对于1920宽的缩放比例, 可根据自己需要修改
      let clientWidth = document.documentElement.clientWidth;
      console.log("Page width", clientWidth)

      // 如果是首次加载，记录原始屏幕宽度
      // if (!originalClientWidth) {
      //   originalClientWidth = clientWidth;
      //   console.log('clientWidth', clientWidth)
      // }

      // 计算屏幕横向缩小的百分比
      const scalePercentage = clientWidth / originalClientWidth;

      // 设置页面根节点字体大小, 字体大小最小为12
      console.log('set');
      let fontSize = baseSize * Math.min(scalePercentage, 2) > 12? baseSize * Math.min(scalePercentage, 2) : 12;
      document.documentElement.style.fontSize = fontSize + 'px';
    }

    setRem();
    window.addEventListener("resize", resizeThrottler, false);
    let resizeTimeout;

    function resizeThrottler() {
      // ignore resize events as long as an actualResizeHandler execution is in the queue
      if (!resizeTimeout) {
        resizeTimeout = setTimeout(function () {
          resizeTimeout = null;
          setRem();
          // The actualResizeHandler will execute at a rate of 15fps
        }, 66);
      }
    }
  })();