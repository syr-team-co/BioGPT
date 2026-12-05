/**
 * 节流函数，返回被节流的新函数，函数第一次会立即触发
 * @param fn  希望节流的函数
 * @param time  节流时间 ms
 * @return {(function(...[*]): void)|*} 返回的新函数
 * @private
 */
export function _throttle(fn, time) {
  let timer = null

  return function(...args) {
    let context = this
    if (timer === null) {
      fn.apply(context, args)
      timer = setTimeout(()=>{
        timer = null
      }, time)
    }
  }
}

export function _debounce(fn, delay) {
  let timer = null

  return function(...args) {
    let context = this
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    timer = setTimeout(()=> {
      fn.apply(context, args)
    }, delay)
  }
}

export function _getType (val) {
  return Object.prototype.toString.call(val).slice(8, -1).toLowerCase()
}

/**
 * 批量替换对象的key为新key
 * @param obj 原对象
 * @param keyMap 替换map Record<string, string>
 * @return {*[]|{}}
 */
export function renameKeys(obj, keyMap) {
  return Object.keys(obj).reduce((acc, key) => {
    const newKey = keyMap[key] || key;
    acc[newKey] = typeof obj[key] === 'object' ? renameKeys(obj[key], keyMap) : obj[key];
    return acc;
  }, Array.isArray(obj) ? [] : {});
}

