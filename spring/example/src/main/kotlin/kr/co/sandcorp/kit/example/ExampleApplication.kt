package kr.co.sandcorp.kit.example

import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.runApplication

/** 키트 스타터를 쓰는 예제 앱(booking-settlement 데모 백엔드의 Spring 판 — 화면은 Django 판과 같은 UI). */
@SpringBootApplication
class ExampleApplication

fun main(args: Array<String>) {
    runApplication<ExampleApplication>(*args)
}
