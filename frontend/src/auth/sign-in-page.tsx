import { useEffect, useState, type ReactElement } from 'react'
import { api } from '../api/client'
import { navigate } from '../app/navigation'
import { TopBar } from '../app/top-bar'

export function SignInPage(): ReactElement {
  const [googleEnabled, setGoogleEnabled] = useState(false)

  // Already signed in: go home. A 401 here is the normal case (client skips the redirect on /signin).
  useEffect(() => {
    let live = true
    api
      .get('/api/me')
      .then(() => {
        if (live) navigate('/')
      })
      .catch(() => undefined)
    api
      .get('/auth/providers')
      .then((providers) => {
        if (live) setGoogleEnabled(providers.google === true)
      })
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [])

  return (
    <div className="screen-page settings-screen">
      <TopBar />
      <div className="settings identity-layout">
        <div />
        <main className="sheet identity-sheet">
          <h1>Sign in to aHoy</h1>
          <section className="sect" aria-label="Sign-in options">
            <p className="lead">
              aHoy reads the repos, pages and PDFs you choose and sends context to Google Gemini.
            </p>
            <div className="addrow sign-in-actions">
              <button
                type="button"
                className="btn quiet"
                onClick={() => window.location.assign('/auth/github/login')}
              >
                Sign in with GitHub
              </button>
              {googleEnabled && (
                <button
                  type="button"
                  className="google-sign-in"
                  onClick={() => window.location.assign('/auth/google/login')}
                >
                  <img src={GOOGLE_BUTTON} width="180" height="40" alt="Sign in with Google" />
                </button>
              )}
            </div>
          </section>
        </main>
      </div>
    </div>
  )
}

// Google's pre-approved light button, embedded to keep sign-in self-contained.
const GOOGLE_BUTTON =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAWgAAABQCAYAAAA0u++hAAAACXBIWXMAABYlAAAWJQFJUiTwAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAOdEVYdFNvZnR3YXJlAEZpZ21hnrGWYwAAF0FJREFUeAHtnQuMHdV5x7+ZuXe9D6/t5bmYRy0IDeAHpIFA2gUKJDRFanEplaxEagoqqBRRLGQaN1LBgNI6xCVYkCa1KhQhJJyWEEhSGtwqJX4QGkFrHHACxcsSE9tpm315d313996Zfv+58+0eTmfuY71z79z197PPzty5c8+8zvnPN9/5zhmHLDZs3PibbuDfGBCtDShYQYqiKEpqOER7ebLXc7wHNm/ePGB9V2bTpk3Lxo5N3E8UrCdFURSl4bjkPNrZ0fkA6/EwPocCDXEePzb+b2w1X9Le3k5X9l1J5517HqdzSVEURUmPQ4cO0a49u+nV114NP8Oi7urougYi7WHBpZd/7K95sranp4f+7M67aNXKlXQSzyuKoijp0t3dHWruZR+9lN7Y/yYdKxR6i8Vi+549e150Nm7cuKIYlN7Fip//3F9QjwqzoihKUxgaGqIvb/0yRJpN6eAatxSU7scXl7J6qzgriqI0D2hwH7uYgRM4a134nfHhyt/oI0VRFKW5oP0v4kaXIoFevnw5KYqiKM1FgjPYeF7hkqIoipJJVKAVRVEyigq0oihKRlGBVhRFySgq0IqiKBlFBVpRFCWjqEAriqJkFBVoRVGUjKICrSiKklFUoBVFUTKKCrSiKEpGUYFWFEXJKDnKKvv2UvD66xT0HyA68A7R2BjR+Fj4ldO1mOiMXiJMV19CzsUXE625mBRFURYS2RLoXxyh4F9epODZb4Zi7DgOURDw/yCcx/u5MB/guwP9rNS8ZN8bFDy9naj3TBbr1eR8Zh3RaaeRoihKq5MNgWbB9f/+MaIdLxL5bjjOHoAYAxFnmQ+Xhn9ccrw8z+aJ/meE6Ps/JHrpR0TXXUW07iYW6lNIURSlVWm6QAff284W8BMUjEyQ43qhxUxBWYQdcz3js+PAdc7inGvj1fkQvEW8MD+7xr/+gC3rH5dF+hPXkKIoSivS3EbCb2whenoLOVMj5OZYgl12Xzg+3vUSei9AYK4fLQwtaxbzwMcnvPeWxRr/sMCf4jRJdPgg0SOPED31FCmKorQizRHowijR336Wgp1PUpAvUZBjYUXyWJjxEi64niHNkSCHLg64NiDMbD3PWNqwpF23LMwBC3PAwuwXOB0rT7GMfdrSuKgoitJKNMfF8eSnKXj/baJFORjLoUuDfE4uC7GXI58F18G9ww9mGgZn/NChGFPkzeD1YDGHH7C8yKkUrcOp93Sih79UjvZQFEVpMRov0LvuJxrdR9SRi6ximhFox8dnuCpysyIMK9qPIjlmMgnKyWdBdvxoUSTMoVDzd6dDnP+Gp72kKIrSijRWoPufJnrnq0SdXuidiMzj8oxY0QEsZ3Z7sGntdi8j53dvLsc4n3ferCUMl8WBA5xfP9G3ng3D8yKlL6deFuWHH1FxVhSlpWmcQB/7GYvqF1icp0Nfc+AFofXrhA2DWIGtZwg0wuxOXk7u799GzrWfis8LQr0m6pyy9vfYz7yDGwO/TnTkSFmUMybO77//Pr3yyivhFFx00UVhOuussxJ/s2PHDhodHaUrrrii4npZQ46z1fY7iVY+Htl3KXfYfyQci9IaNE6g33uI//RT0MWNenkWZ4/F2SsbzKEbg01qnz84F19H7i33k9PZXXven7yexXoN0Ve/QnTHnZkRZ1SMDRs2hBUljltvvZXWr19PS5Ys+cDyBx98kJ544olwHhXqhRde+H/rZBHcVG6//faZz9u3b29pMXj00UfDBI7nOvT19c2I5O7du1MVetzUUXaQMB8Htn/zzTeHaSHcRKuB+rdu3bpwHuUR5bJVaEwUx+R7RENPcqMgi3JnKbSina5pChZzA183T7uLNM3Lg6vWknfnlvrEWYAob3ooU+KMQpEkzgCVCOvYFQlCZ+YjlTvr2Mda6dhbgWrXAZ+feeaZMGXhWFGecDPATSVJnAH2G+ug7JnHqGSPxljQhx8qbwkhGwhb9vzws5N3qOQ5VHTbqHjqauq66UFaKKDwS4WG1QVrBW4NVJz9+/eHlRpgHpXlvvvum/ktrBr7sbQVwPFV+txqwNrC9QFx10GekGTdZlpmprUvYJ/EnYZyh/2FIEvZwhRPPHgyaPVrtVBpjECP72KfM2KZy51RRKR9t0Qlp40KbSdR93WP0ULB9DcDVNw48YIrA0CsTYHetm3bzCMqhL0V3BsA+wpw/BCH66+/nloZuJ9wnXA8cEdl9TqgrJjijH1GeYpzL2E5yhvWRxmVY1SySfoCPbaTaPogu5jdsgUNpwrC5hCswcsmnRx5599G7uIzaaFgijNEKq4CoMJL45NdkSAEqDitiPg2FwLy5JPl40EZkhs9wL5u2bKl4m+wDsocrGmUQyW7pC/Q43soCLtiRz0Dw9hmRG6wa4M3f6zYRSeddRMtVCr5Ak2r2f6NPFpDJJIsHFh28siK32A93BBE8MUvaueBvGW/sBzfS16yXSxH5a3XvWL6Ys0bT1w0gfhwZX/s/a+GeZ7s7ZmYx5vkMjL3T85X0nWQ/Mxt47N57HJek8C6OHZsE+vJE0e959u0nPHbauJsrluPOOP45FrJPiOPeq+XnQfOU62Nlfg9yqg8odrnzbyG1c5/Wsc43zgbPndvONzFlzY/TGkQDHyanNHvhuHJ0vcE3bh936VCsZ2mu/+All3weM35feE7U2FGYfBH4PO0HPvsRH/DbiuICAm/ccIQPhnPAzcJJyhPe5c6dOvVeUoDs9UYQIjrqQwoJOLbjLOIUJBQMSXSwwa/wfZuuOGG8LPtHzUbL+F/RD7iE7epd99XrFgxMz8wMDAzb/pIcTw4BtPyM8H2km5eJshjDaJ3IuIiJFDR0HAm4Mkk7ukEvlhpMJPtm9fBPIdmVEYSZgSLHcWRFNkDQcC5qdU1ZB9/WlEzUtaSjA3sL85XkshWK68AZRbXJSkPnC+ct7jzjvOG7ctND5jnopYoDnETJR1jtf2bb+7d+OfhNHUL2pnGCXVDofzA6HSOx26OPLUt/RjVw3NvYJcjtUdYHnKHRR6pvx9tKIikm2QcaYq2H/ZIDKi7nSvi1ZQK4raQSgghwl1ZHi2PFxQ203qzESugFlAoK7XkY9+lsWm+QGWotH/4vhYLTywoOc9xj+y2EOLcxAm0uV6avvNKYZcQB3yPm2YtQmDmk1Z8M/Yn6eYtyJMXhM/ebxxTtfIKJBImLg/81jR4bOS8zVU87QZWlCsk5CuCLfvX6JDX1MPsgqmD0QBHbjT4UdRr0CkPgpTv+nBd+ZV4l0vcyuizwPuuRyU3R9Psxy5GU5+nJUwd3BTKVrQflK3rcJ6Xlfi3w5MeHS1QasASMgsMLjAKGaypJEugFlCQzMIOQYJVBmsVU2wXBahWgUblEstt3759YZI8hEqWz1yQfYNQYp+xTbti2hEJSZiiFHejsZfFhcuh4pkukGpCB2sN58i8GeAGhmWSKlmC+A7Hi+PG8Zs3DIljrgXzGqfR0IdrYIozDAzZbwiVeZwSVmpboGKcCDhn+C3KK6bmsZtRMeYyM7Ze3DjYB+SB/ZE2grnUKQk5FKRMxpVLe91GkL4FXRouC3MQRIZveeAjBHO4Tomc3NzuRtFQ/tGods7M4P4zZnowOxqebD8wBv7H2kcnKbSk00AqoV3IzdjZeh+bxEcm2I/r0gEBlTWusiRhW2xS4KWypBHja7tO5NFT3BESFlbt3GBfpdKIb9i8ucSJtm1Fm+vUYoWKhY3zImIqDYrVkHIhx2U2CMtxYH9qcfGYglRJoEU8qyGuCvmNLVzmOZPwPZwvuNLkeuF8yHpS1gUIq3mOJA9sV8orzqlEAQEzIso+d0CeVnEe52JImDeEOPeXlEs5Rjm+RlnRDemoEgT+zFgZTvTZCW3haXJzc+iUQrPuChHn8rhK4syg2ZtCtM0ZsSZrjOkUkbs97sZxDW4ovLjwtVq7dmFNivSQBr5aSGqgMR/z57ujTJL7AstNoallu2ajn91wZwovhEcqVaUONWlHbCQ1BJrbTaNjkjw5VErmubNdPkllDcdi3kzM35kCXykaxi6vptDaBknSDXsuoilDMMhxVDpGc98b2bkn/SgOr5uc4nB53okG24+E1YNUTuwjaqvfd1T2Oc+K86wAO7MryAD/5u+IyKHGiTSQQmw2ZEjBEx8dRLxaATMrUDU/aa3+yKR80rQQKu37XLZrWtGoPHLsZkXCOhIBIC4NbMsUpkaMU5EkUnPxn5q/qSbqlRrw4p60zHNXrazhe/HZ2udWqHbjM6+hKfK1tg1IREg9T3t2FE6lpwzzWGo1qOaD1AU6cNlCDgbLYXbGuwaR0KAXTL1bnxkfKawz491w4teLWf4BceY/3Yuo4cgjGRL8c1JBINjVrF6zIlWr0LVW+GZ0vpjvbdp+aLHopLLKIzBEQJbJ+U4KC0yL+Tx282mjkjChLMAAiMMcP8Xct3rKmtmoJr+1Bbqe8prkmqt27uq9yVUKk6xEra7D+SB9H3T7KgoK/aHvWQYE9VlZS0Rh8oefp/xpd9aRYVnlQ7vZ1mD7RYZxP42+h+85Lf+zUMmHCrEw/XzSW60SSRUojkYWomYjAix+UDMBsd5MC0wiPmwru5Wwj9v03dZKvf73LFNvmTfrU1yHsSQaeZ7St6C7+igYeq4c+0xlUS6xQE9zwrtQpsb/g7q4IdH1ltWU33f/FH+dqut9e19A22aMhijUzpm1oJfXtrk5AR+ahB5Vcl2YFlAthcvMp9rdvpGPYVkA4iq+S7PDDZAKZYblyaO42Zmn1QQK+4ybjrjLJESvVivdbsQzb2CmYYFzWenc2JEx8ltzTBnkUcnCTYpIMfOodgOqt8zb5ymLvXfTbyTsWENFluVpbhic4lTgNM7ifJTTMM//7/Qg/fzI1pqzW77U4URV06FRviE4fjjwP24NgfEPIv3h0ykVJChfBKBSWE69jUFmBbLH+7BpdDhQs7GtY9O9YQqDuZ64mOzlrYTZOCbdvmu52ds+V7ux2BTCSp1UgCny5u/sPCphfm8KtHldKuUhvTLrwcxbeg8mERee2QhSF2in+2qadpdRgYVxgkVZxHmE0xCbsr/kdV4//BgdnRyg+eLnoz59a/8kFd1pKjlF8t2yUIddzEO59unScygVUFnsFum4giUhSUKtIVpmoTdHzBNQkeBTbEZhaibyuA/Mm5d9Xs3PSdbjXDC7kzcSO/pAIoMqPWHhO6xjdm23rUdp+AMi/HHIwEuCeX7NAaawzSSjwQ5FNffFvvHG5YG8k/avEuZTk9SbuGsoYYoIAa0nfHU+aMxodqfdReOHHqBJ1kj0DTnG03Ge4l3bo77DaYT+6Z3bad3K+Qlf2frKGE3liuxLccnjQ3R9L+y56Abl+xFeSPtrKQk0QME07+goPGZ0gTxiC/VEDyBsz4w7RaERK9FuRT+R/NDAdHMIcQNRmb0PZdlcBNp2UeG6IG8ZJa5RLhOUN/NpTQRFxpEwhTbuySuuY410XpIGROlJZ4quPQ62HUonwi/iKUIseZhjawh2KB3OIdaX6yp5yFgbuDGa46XUW+bN+oR8MI/tmWOxmE8Qdpx92jREoDtOv5sOvv9AWZw5jUcCfZSlcpTFcpSFs3/khzT5X3fRZ88/vmFHt+0bpKfeGSQv10Z5L0+lUo48J09ewNPAC1+pdd35cIOk9/CAC4jgdtPCtUXZXBfDi9baAi3B+qaVbOdrV64TBYiR/aicFOM9H9Eb8rQk27R9uo1EhE2GEZX9qeQWkDj9pOOX+GdT+JMsVeQR17km7uaRlId03LKRfM3zbN9kxEip9/xLfRLLuNL+YV3U1UbSkI4qaADsPONudmsQ+505sTAPcovdoF9OQ36Ov8vT9448Sw/tv5MOFw7RXPjKTw7Sva++RYU8W9BtnPITVMxP0nSuQEWPp84U+d40febS9A9bLnwl1wUK1VwGS8f6krd5Nxfr8EQdgN10c4Ckc29by8fj3qh3MKk0ka7Y1XqnimWLclLt5oT14sYzt/PCOkmWJb6v1P1dBjuqNBKffG/vr/QxOJ6XJeDYcC6Syot5vuYSr348pD6anVAsDdOO/zyXRorDbD07NMYCfZQt5zHK8zTPbo52ni6mEVpM3W2/Srf8yu100xmfqCnv9yaO0m3//iPadXiCN9RBOb+TcsU2nrZTrrSI8n4beaU8f26jsxfn6ft/vJQaiTwq2R0i5utRyexdKJgjeEGAGn3nP9GQayxDVDbyMTgJafiyh1Gd681b8pOIDOn5Wc+xSj2QENS5dA4yO9eYZd4cpXGuI/vJ8clwo2L0NPp6ymh2DRNo8JPDW2nne/fQBBvuR9lyHmMP8VjQxgni3MHLunhZN08X8zpddOqis+nmM66lX192Ea3uPoeW5jrDfEaKE/SziUHaOThA3zn8Lv3gF0MUlBaHiaY7WIw72e/cTvlSO88vYpFmsQ4FOk97/ugMOnOJR62MjN1cabwGcxSyLFl5ilIv0pGr0ngnEFTxJQNzqNtWpGHDjZpcyG6Ow5PvsaX7OIuyyyKcY390niY4HWORLiDRIpqmNppmn/HAsUHa3P8c+fTt2a7Z6H2ITuL+Ihbkdp528SIkvOQwR4HnhqN8BNGoeWHX8uglAfd8tKflxdkctxjEibT5zkPQ6q+eUk5cYIxIdIVYs3FuBrMhb6G80Qc0VKDBtSseobfG3qD/Hnk5FGYIMoR5kqdIUxBndntgSNFSeVj+mX7dTjRcaeBjvsTO7RIvnibHnca4puQHhfCQAm4M9Dk5jktFbJRXXXXqIrrnshR7pzQIeVURQKFEAZZYWLPVWaj1bRWKkkXEhSJuDVjJKNNidEjDrB0JslBoqItDOFYcoS/++HforfG3WaQ7OHWyJd3J065wWuBlk+z6KLJQh2M6m5YwBBoD9bOF7bPLIvA7yGeXRjmxi4P9z0GpI5y6bGG77Hc+t2MJ/fNvr6JzFrfRQgCtzLUMrSiNiVnwhyrKXJGwwVpi+5PemNNqiIujIVEcNh25pbTpIzvpk8v/JBRipKkowbURDsgvr6yafV9VSBC9ESUczQPjSSO5RXLDNMVHFFnUzhS7O6Zo1cnttOfGNQtGnIG0aFdqFa/Wsq4orUKtEVESwbKQaIoFbfLikefoawNfpwOFEfZDd4TW81TkgxaRtsHIGninIbGLJGBR99mKhtUMKzqILOiA87nrQ6vokY+soYUMHu3MgernO0JEUbKERFmYEVHHE5mSVZrSSBjHb/WupdXLrqDHB56i7Yd2lq3nwJ15RRVwIpvZpDyaqAzIX2RXSNmSJp6/8uRT6C8vvJyuPrWXFjr1jMKlKK2OhOadKA3fTRdosLy9l/7qgg10x4o/pC3vfpN2Dr0dRnDIyHO2OAfRm1IIgyEFLMqORz1tOVq9+Ez6/PnX0lWnnE2KoiitTiYEWji7/TTaeuEd4fzuoZ/SLk57hn9Kw8UJOlj4JQ1Pj4fW9NK2TlridoWx0efwb/p6LqS+kz5Ey3IdpCiKslDIlECb9PVcECZFUZQTlaZEcSiKoijVUYFWFEXJKCrQiqIoGUUFWlEUJaOoQCuKomQUFWhFUZSMogKtKIqSUVSgFUVRMooKtKIoSkZRgVYURckoKtCKoigZRQVaURQlo7gOOQOYOdDfT4qiKEpzOXT4UDhlbd7r+hQ8jw/9/QdIURRFaS67du8uzzjBXtdxgufChXt20+DQICmKoijNARr86muvhvMeeQ94L+9+eeDjfR/vKRZLV7y5/01auXIldXTowPeKoiiNBOL8tW1/R4VCAW+T2vrwFx/e7uGLyy+7/BU3532Kv+jdzZb00NAQndTTQ93d3aQoiqKkB9r/XmOr+Rv/+A80NjYGcd7b1dF1y0svvVSYeWX2+vXrl3mLvE0OuXeToiiK0nBgObM4b2KGo88fZOPGjSuKVNxEgXMxf7yEFEVRlNRwHGeAguD5gNsDt2ze8pL53f8Bjr811F/OMicAAAAASUVORK5CYII='
