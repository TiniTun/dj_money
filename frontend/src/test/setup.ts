import '@testing-library/jest-dom/vitest'
import { cleanup, configure } from '@testing-library/react'
import { afterEach } from 'vitest'

// The image is also built on a Raspberry Pi, where the first cold render takes over the default 1 s.
configure({ asyncUtilTimeout: 10_000 })

// Vitest has no globals here, so Testing Library cannot unmount components by itself.
afterEach(cleanup)

// jsdom lacks these browser APIs, and Radix Select (the currency switcher) calls them.
Element.prototype.hasPointerCapture = () => false
Element.prototype.setPointerCapture = () => {}
Element.prototype.releasePointerCapture = () => {}
Element.prototype.scrollIntoView = () => {}
