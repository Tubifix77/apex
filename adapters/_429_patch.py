                    if resp.status == 429:
                        err_msg = ""
                        if isinstance(body, dict):
                            err_msg = body.get("error", {}).get("message", "")
                        elif isinstance(body, list) and body:
                            err_msg = str(body[0])
                        print(f"[gemini_flash] 429 body: {body}")
                        is_daily = "quota" in err_msg.lower() or "exceeded" in err_msg.lower()
                        record_error(self.state, self.config.key, is_quota=is_daily)
                        msg = "Daily quota exhausted" if is_daily else f"Rate limited (RPM) — wait 60s. Body: {body}"
                        return self._make_error(msg, is_quota=is_daily)
