// Operator sign-in on a shared login (see backend core/operators.py).
//
// The device keeps the sign-in token in localStorage and sends it on every API
// call (header X-Operator-Session). The server decides who it is and ends it
// after 15 idle minutes. When a signed action answers 428 operator_required,
// the sign-in box opens; once someone signs in, the same call is sent again.
// Closing the box without signing in fails the call with the server's message.
// A 403 store_staff_required (commissary staff signed in on a store device trying
// store work) opens the box the same way, with the server's message, so a store
// person can switch in; the call is then sent again. The error carries
// signInShown = true so a page does not open the box a second time.

import axios from 'axios'

const TOKEN_KEY = 'operator-session-token'
const HEADER    = 'X-Operator-Session'

export function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) || null } catch { return null }
}

export function setToken(token) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
  } catch { /* private mode: the token lives only as long as the page */ }
  memoryToken = token || null
}

let memoryToken = null
let opener = null           // set by OperatorProvider: (reason?) => Promise (resolves on sign-in)
let installed = false

export function setSignInOpener(fn) { opener = fn }

export function installOperatorInterceptors() {
  if (installed) return
  installed = true

  axios.interceptors.request.use(config => {
    const token = getToken() || memoryToken
    if (token) {
      config.headers = config.headers || {}
      config.headers[HEADER] = token
    }
    return config
  })

  axios.interceptors.response.use(undefined, async error => {
    const res = error.response
    const config = error.config
    const code = res?.data?.code
    const needsPerson = (res?.status === 428 && code === 'operator_required')
                     || (res?.status === 403 && code === 'store_staff_required')
    if (needsPerson && config && !config._operatorRetry && opener) {
      error.signInShown = true
      try {
        await opener(code === 'store_staff_required' ? res.data.error : null)
      } catch {
        return Promise.reject(error)        // closed without signing in
      }
      return axios({ ...config, _operatorRetry: true })
    }
    return Promise.reject(error)
  })
}
