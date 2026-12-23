package com.elder.web;

import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;

/** 三个页面的入口路由（页面本体是 resources/static 下的静态文件，零构建）。 */
@Controller
public class PageController {

    @GetMapping("/")
    public String elder() {
        return "forward:/elder.html";
    }

    @GetMapping("/admin")
    public String admin() {
        return "forward:/admin.html";
    }

    @GetMapping("/family")
    public String family() {
        return "forward:/family.html";
    }
}
